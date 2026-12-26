"""CPU preparation runner. Only approved native publishers may write to social platforms."""

import argparse
import logging
import os
import sqlite3
import threading
import time

from . import alerts, generator, provider_gate, sources, store
from .model import click_prefix, group_key, signature

LOG = logging.getLogger(__name__)


def alert_item(task, reason, outcome="到点使用现行文案"):
    return dict(
        key=task["key"],
        endpoint=task["endpoint"],
        title=task.get("title") or task["content"],
        language=task["language"],
        reason=reason,
        outcome=outcome,
        publish_batch=task.get("publish_batch", ""),
    )


def generate_batch(c, batch, tasks, runner=generator.run):
    batch_keys = store.dump([t["key"] for t in tasks])
    # Cover the interval between the dispatch snapshot and a model request,
    # including the short delay before native final receipts reach this ledger.
    fb_keys = [t["key"] for t in tasks if t["endpoint"] == "fb"]
    try:
        taken = sources.fb_taken(fb_keys)
    except sqlite3.Error as exc:
        LOG.warning("FB caption receipt check unavailable: %s", type(exc).__name__)
    else:
        tasks = [t for t in tasks if t["key"] not in taken]
    errors = {}
    ready = []
    for t in tasks:
        try:
            click_prefix(t["language"])
        except ValueError as exc:
            errors[t["key"]] = str(exc)
        if t.get("evidence_error"):
            errors[t["key"]] = t["evidence_error"]
        if (
            not all(group_key(t))
            or not t["facts"]
            or (t["endpoint"] == "x_drama" and not t.get("episode"))
        ):
            errors[t["key"]] = "insufficient_evidence"
        if t["key"] not in errors:
            ready.append(t)
    tokens = [None, None]
    calls = 0
    provider_errors = []
    deferred = set()
    ready = store.with_provider_model_retries(c, ready)
    for chunk in generator.splits(store.with_x_copy_context(c, ready)) if ready else ():
        by_key = {t["key"]: t for t in chunk}
        submitted = set()

        def emit(item):
            identity = item.get("id")
            if identity not in by_key or identity in submitted:
                return
            try:
                if item.get("error"):
                    raise ValueError("insufficient_evidence")
                try:
                    store.accept(c, batch, by_key[identity], item)
                except sqlite3.OperationalError as exc:
                    if c.in_transaction or "locked" not in str(exc).lower():
                        raise
                    LOG.warning("caption batch %s locked, retrying local draft save", batch)
                    store.accept(c, batch, by_key[identity], item)
            except (ValueError, TypeError) as exc:
                errors[identity] = str(exc)[:120] or "invalid_output"
            submitted.add(identity)

        missed = "missing_model_row"
        retry_model = chunk[0].get("provider_retry_model")
        models = (retry_model,) if retry_model else (None, generator.CAPACITY_FALLBACK_MODEL)
        for model in models:
            gate = c.execute("SELECT until_at,probe_batch FROM provider_backoff WHERE id=1").fetchone()
            if gate and (gate["until_at"] > time.time() or gate["probe_batch"] != batch):
                deferred.update(by_key.keys() - submitted)
                break
            request = chunk
            if model:
                # Receipts or streamed drafts can settle rows while the primary is running.
                active = {r[0] for r in c.execute(
                    """SELECT key FROM jobs WHERE key IN (SELECT value FROM json_each(?))
                    AND batch=? AND state='generating' AND final IS NULL""",
                    (store.dump(list(by_key)), batch),
                )}
                request = [t for t in chunk if t["key"] in active and t["key"] not in submitted]
                if not request:
                    break
                if retry_model:
                    LOG.info("caption batch %s persisted 429 retry model=%s tasks=%s", batch, model, len(request))
                else:
                    fallback = dict(model=model, keys=[t["key"] for t in request], outcome="attempted")
                    primary_error["fallback"] = fallback
                    LOG.info("caption batch %s capacity fallback model=%s tasks=%s", batch, model, len(request))
            usage = {}
            retry_outcome, retry_error = "failed", ""
            calls += 1
            try:
                # Refresh after earlier streamed rows/chunks and before retries
                # or capacity fallback. Only the affected X tasks get examples.
                request = [dict(t, _angle_batch=batch) for t in store.with_x_copy_context(c, request)]
                if model:
                    runner(request, emit, usage, model=model)
                    if not retry_model:
                        fallback.update(outcome="completed", observed_model=usage.get("model"))
                else:
                    runner(request, emit, usage)
                retry_outcome = "completed"
                if gate:
                    c.execute("DELETE FROM provider_backoff WHERE id=1 AND probe_batch=?", (batch,))
                    c.commit()
                break
            except provider_gate.Deferred as exc:
                retry_outcome = "deferred"
                calls -= 1  # Local pacing is not an upstream request or a failed draft.
                deferred.update(by_key.keys() - submitted)
                LOG.info("caption batch %s waiting for provider %s until=%.0f", batch, exc.reason, exc.until)
                break
            except Exception as exc:
                is_provider = isinstance(exc, generator.ProviderError)
                detail = exc.details if is_provider else {"exception": type(exc).__name__}
                reason = str(exc) if is_provider else "codex_generation_failed"
                if isinstance(exc, sqlite3.OperationalError) and "locked" in str(exc).lower():
                    reason = "caption_database_locked"
                    detail["local"] = reason
                retry_error = reason
                error = dict(keys=[t["key"] for t in request], reason=reason, details=detail,
                             model=usage.get("model") or model or "default")
                provider_errors.append(error)
                LOG.warning("caption batch %s provider model=%s details=%s", batch, error["model"], store.dump(detail))
                if not model and is_provider and exc.at_capacity and usage.get("model") != generator.CAPACITY_FALLBACK_MODEL:
                    primary_error = error
                    continue
                if model and not retry_model:
                    fallback.update(outcome="failed", observed_model=usage.get("model"))
                if is_provider and exc.rate_limited:
                    until = getattr(exc, "provider_gate_until", None)
                    if until is None:
                        until = provider_gate.record_limit(store.ROOT / "work", exc.retry_after)
                    until = store.record_rate_limit(c, batch, exc.retry_after, until=until)
                    if not model and usage.get("model") != generator.CAPACITY_FALLBACK_MODEL:
                        queued = store.queue_provider_model_retry(
                            c, batch, [t["key"] for t in request], usage.get("model") or "default",
                            generator.CAPACITY_FALLBACK_MODEL,
                        )
                        if queued:
                            error["fallback"] = dict(model=generator.CAPACITY_FALLBACK_MODEL,
                                                     keys=queued, outcome="queued_after_cooldown")
                    LOG.warning("caption provider cooldown until=%.0f batch=%s", until, batch)
                    deferred.update(by_key.keys() - submitted)
                missed = str(exc) if str(exc) in alerts.SERVICE_REASONS else (
                    reason if reason == "caption_database_locked" else "codex_generation_failed")
                break
            finally:
                calls += usage.get("planning_calls", 0)
                if retry_model and retry_outcome != "deferred":
                    store.record_provider_model_retry(c, batch, request, usage.get("model"), retry_outcome, retry_error)
                for i, k in enumerate(("inputTokens", "outputTokens")):
                    if k in usage:
                        tokens[i] = (tokens[i] or 0) + usage[k]
        for k in by_key.keys() - submitted:
            errors[k] = missed
    store.defer_provider_jobs(c, batch, deferred)
    failed = []
    for t in tasks:
        if t["key"] in deferred:
            continue
        reason = errors.get(t["key"], "missing_model_row")
        if store.fail(c, batch, t["key"], reason) == "failed":
            failed.append(alert_item(t, reason, "重试一次仍失败，到点使用现行文案"))
    accepted = c.execute(
        """SELECT count(*) FROM jobs WHERE key IN (SELECT value FROM json_each(?))
           AND batch=? AND draft IS NOT NULL""", (batch_keys, batch)
    ).fetchone()[0]
    c.execute(
        "UPDATE batches SET finished=?,accepted=?,input_tokens=?,output_tokens=?,calls=?,reason=? WHERE id=?",
        (time.time(), accepted, *tokens, calls, store.dump(provider_errors) if provider_errors else "", batch),
    )
    alerts.add(c, "batch:" + str(batch), failed)
    c.commit()


def sync_receipts(c):
    paths = {store.SOURCES["fa"][1], store.SOURCES["xm"][1], store.TAG_POSTS}
    for path in paths:
        name = "receipt:" + str(path)
        cursor = c.execute("SELECT value FROM cursors WHERE name=?", (name,)).fetchone()
        with store.connection(path, readonly=True) as src:
            for index, raw in enumerate(src.execute(
                "SELECT rowid _ord,* FROM story_copy_receipt WHERE rowid>? ORDER BY rowid LIMIT 1000",
                (cursor[0] if cursor else 0,),
            ), 1):
                r = dict(raw)
                key = r["task_key"]
                job = c.execute("SELECT * FROM jobs WHERE key=?", (key,)).fetchone()
                task = sources.obj(job["payload"]) if job else None
                if not task:
                    prefix, kind, ident = key.split(":", 2)
                    if prefix == "fb":
                        family, table, field = (
                            ("fa", "fb_auto_task", "id")
                            if kind == "auto"
                            else ("fv", "fb_video_task", "task_id")
                        )
                        row = src.execute(
                            "SELECT rowid _ord,* FROM "
                            + table
                            + " WHERE "
                            + field
                            + "=?",
                            (ident,),
                        ).fetchone()
                        if row:
                            task = sources.fb_task(family, dict(row))
                    elif prefix == "tag" and kind == "auto":
                        with store.connection(
                            store.SOURCES["ta"][1], readonly=True
                        ) as tag:
                            row = tag.execute(
                                "SELECT * FROM x_auto_task WHERE id=?", (ident,)
                            ).fetchone()
                            if row:
                                task = sources.tag_task(dict(row))
                    else:
                        row = src.execute(
                            "SELECT * FROM x_post_queue WHERE id=?", (ident,)
                        ).fetchone()
                        if row:
                            task = sources.x_task(src, dict(row), tag=prefix == "tag")
                    if task and not store.enqueue(c, task):
                        task = None
                if task:
                    oldreason = job["reason"] if job else ""
                    retry = c.execute(
                        "SELECT 1 FROM retries WHERE key=?", (key,)
                    ).fetchone()
                    c.execute(
                        "UPDATE jobs SET state=?,reason=?,final=?,short=? WHERE key=?",
                        (
                            r["source"],
                            r["reason"],
                            r["final_text"],
                            r["short_url"],
                            key,
                        ),
                    )
                    # A native receipt freezes the copy. Cancel pending retries,
                    # preserving the first failure and never replaying publication.
                    c.execute(
                        "UPDATE retries SET state='finalized',reason=?,finished=? WHERE key=? AND state IN ('pending','generating')",
                        (r["reason"], time.time(), key),
                    )
                    if r["source"] == "legacy" and not oldreason and not retry:
                        alerts.add(
                            c,
                            "receipt-batch:"
                            + str(
                                r["batch"]
                                or (
                                    str(int(r["created"] // 60))
                                    + "-"
                                    + signature("|".join(group_key(task)))[:12]
                                )
                            ),
                            [alert_item(task, r["reason"], "已采用现行文案")],
                        )
                c.execute(
                    "INSERT OR REPLACE INTO cursors VALUES(?,?)", (name, r["_ord"])
                )
                if index % 16 == 0:
                    c.commit()  # Advance the cursor atomically with the finalized rows.
        c.commit()


def background(fn, delay):
    while True:
        try:
            with store.connection() as c:
                fn(c)
        except Exception:
            LOG.exception("story copy auxiliary cycle %s", fn.__name__)
        time.sleep(delay)


def restore(c, batch_id=None):
    # Startup may recover all abandoned batches. A live worker may recover only its own.
    for (batch,) in c.execute(
        "SELECT id FROM batches WHERE finished IS NULL AND (? IS NULL OR id=?)",
        (batch_id, batch_id),
    ).fetchall():
        rows = c.execute(
            "SELECT payload FROM jobs WHERE batch=? AND state='generating'", (batch,)
        ).fetchall()
        if c.execute("SELECT 1 FROM provider_backoff WHERE id=1").fetchone():
            # A crash may occur after recording a 429 and before finishing its batch.
            store.defer_provider_jobs(c, batch, [sources.obj(r[0])["key"] for r in rows])
            rows = []
        failed = []
        for row in rows:
            task = sources.obj(row[0])
            if store.fail(c, batch, task["key"], "worker_interrupted") == "failed":
                failed.append(alert_item(task, "worker_interrupted", "重试一次仍失败，到点使用现行文案"))
        c.execute(
            "UPDATE batches SET finished=?,accepted=(SELECT count(*) FROM jobs WHERE batch=? AND draft IS NOT NULL),reason='worker_interrupted' WHERE id=?",
            (time.time(), batch, batch),
        )
        alerts.add(
            c,
            "batch:" + str(batch),
            failed,
        )
    c.commit()


def generation_cycle(runner=generator.run, *, lane="shared"):
    with store.connection() as c:
        publish_order = None
        if c.execute("SELECT 1 FROM jobs WHERE state IN ('pending','retry_wait') AND endpoint='fb' LIMIT 1").fetchone():
            try:
                publish_order = sources.fb_publish_order(time.time())
            except (sqlite3.Error, OSError, ValueError) as exc:
                LOG.warning("FB caption dispatch order unavailable: %s", type(exc).__name__)
        batch, tasks = store.claim(c, lane=lane, publish_order=publish_order)
        if tasks:
            LOG.info("caption batch %s starting %s tasks lane=%s", batch, len(tasks), lane)
            try:
                generate_batch(c, batch, tasks, runner)
            except Exception:
                c.rollback()
                restore(c, batch)
                raise
            LOG.info("caption batch %s finished", batch)
    return bool(tasks)


def generation_loop(lane):
    while True:
        try:
            if not generation_cycle(lane=lane):
                time.sleep(1)
        except Exception:
            LOG.exception("caption generation cycle")
            time.sleep(2)


def concurrency():
    try:
        count = int(os.environ.get("STORY_COPY_CONCURRENCY", "3"))
        if count > 0:
            return count
    except ValueError:
        pass
    LOG.warning("invalid STORY_COPY_CONCURRENCY; using 3")
    return 3


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--init", action="store_true")
    args = parser.parse_args()
    store.initialize()
    if args.init:
        return
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    # Keep the WAL read index available to read-only native publishing identities.
    keeper = __import__("sqlite3").connect(str(store.DB))
    keeper.execute("SELECT count(*) FROM switches").fetchone()
    with store.connection() as c:
        restore(c)
        # Populate deadlines on existing unfinished jobs before the first claims.
        sources.discover(c)
    for fn, delay in ((sources.discover_new_fb, 2), (sources.discover, 2), (sync_receipts, 3), (alerts.deliver, 6)):
        threading.Thread(target=background, args=(fn, delay), daemon=True).start()
    count = concurrency()
    LOG.info("caption generation workers=%s priority=fb_publish_queue", count)
    for i in range(1, count):
        lane = "lookahead" if i == 1 and count >= 3 else "bulk"
        threading.Thread(target=generation_loop, args=(lane,), name="caption-" + str(i), daemon=True).start()
    generation_loop("priority" if count > 1 else "shared")


if __name__ == "__main__":
    main()
