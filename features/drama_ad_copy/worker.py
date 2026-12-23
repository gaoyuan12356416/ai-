"""CPU discovery, hourly spend reconciliation and a single paced model worker."""

from __future__ import annotations

import argparse
import json
import signal
import threading
import time
from contextlib import closing
from datetime import datetime, timedelta

from . import library as lib


def log(event, **fields):
    print(lib.encode(dict(event=event, at=int(time.time()), **fields)), flush=True)


def scan_launches(db, *, now=None):
    """Five-minute discovery, independent from long daily spend reconciliation."""
    from . import catalog

    now = int(now or time.time())
    window = catalog.launch_window(now)
    lib.record_launches(db, window, now)
    # Load missing facts only. Get the newest releases and next planned launches
    # in the first chunk so the generator can start during historical backfill.
    known = {row[0] for row in db.execute("SELECT drama_id FROM dramas WHERE name<>'' AND description<>''")}
    missing = window.keys() - known

    def order(cid):
        created, published, scheduled = window[cid]
        if scheduled and scheduled <= now + 3600:
            return (0, scheduled, cid)
        if published and published >= now - 6 * 3600:
            return (1, -published, cid)
        if scheduled:
            return (2, scheduled, cid)
        if created:
            return (3, -created, cid)
        return (4, -published, cid)

    todo = sorted(missing, key=order)
    log(
        "launch_scan",
        ids=len(window),
        published=sum(bool(r[1]) for r in window.values()),
        planned=sum(bool(r[2]) for r in window.values()),
        missing=len(todo),
    )
    total = failed = 0
    for i in range(0, len(todo), 400):
        try:
            records = catalog.launch_details(set(todo[i : i + 400]), now)
            total += lib.upsert(db, records, int(time.time()))
        except Exception as exc:
            log("launch_details_deferred", offset=i, error=type(exc).__name__)
            failed += 1
            if failed >= 2:
                break
    if not failed:
        with db:
            lib.put_mark(db, "launch_details", now)
    log("launch_materialized", rows=total, failed_batches=failed)
    return total


def refresh(db, *, now=None):
    from . import catalog

    now = int(now or time.time())
    today = datetime.fromtimestamp(now, lib.CST).date()
    since = lib.mark(db, "discover")
    stamp = lib.mark(db, "spend")
    daily = lib.local_day(lib.mark(db, "full")) != today.isoformat()
    requests = [
        tuple(row) for row in db.execute("SELECT drama_id,language FROM wants ORDER BY asked LIMIT 200")
    ]
    if now - since >= 55 or requests:
        try:
            rows = catalog.discover(since or (now - 3600), requests, recent={})
            n = lib.upsert(db, rows, now)
            if requests:
                lib.queue_requests(db, requests, now)
            with db:
                db.executemany("DELETE FROM wants WHERE drama_id=? AND language=?", requests)
                lib.put_mark(db, "discover", now)
            log("copy_incremental", rows=n, requested=len(requests))
        except Exception as exc:
            log(
                "copy_discovery_unavailable",
                error=type(exc).__name__,
                detail=str(exc)[:80] if type(exc) is RuntimeError else "",
            )
    reports = {}
    full_scan = daily and now - lib.mark(db, "last_attempt") >= 600
    if full_scan or now - stamp >= 3600:
        last = lib.mark(db, "last_report")
        past = max(
            7 if daily else 2, (today - datetime.fromtimestamp(last, lib.CST).date()).days + 1 if last else 7
        )
        days = [(today - timedelta(days=i)).isoformat() for i in range(past)]
        with db:
            lib.put_mark(db, "last_attempt", now)
            lib.put_mark(db, "spend", now)
        try:
            reports = catalog.spend(days)
            lib.update_spend(db, reports)
            with db:
                lib.put_mark(db, "last_report", now)
            log("copy_spend", days=len(reports), records=sum(map(len, reports.values())))
        except Exception as exc:
            log("copy_spend_unavailable", error=type(exc).__name__)
    if full_scan:
        pending = [
            tuple(r)
            for r in db.execute(
                "SELECT drama_id,language FROM dramas WHERE description='' OR name='' ORDER BY priority DESC,added DESC LIMIT 1000"
            )
        ]
        rows = catalog.discover(0, pending, recent=reports)
        count = lib.upsert(db, rows, now)
        lib.update_spend(db, {})
        with db:
            if reports:
                lib.put_mark(db, "full", now)
        log("copy_history", rows=count)


def _edition2(batch):
    return {key: [dict(pair, edition=2) for pair in items] for key, items in batch.items()}


def import_pairs(db, cid, lang, batch):
    """Seed a verified generate() result via the same per-channel release path."""
    row = db.execute(
        "SELECT * FROM dramas WHERE drama_id=? AND language=?", (cid, lib.language(lang))
    ).fetchone()
    if not row:
        raise ValueError("unknown_drama_version")
    if not isinstance(batch, dict) or any(key not in lib.PLATFORMS for key in batch):
        raise ValueError("invalid_channels")
    for pairs in batch.values():
        if not isinstance(pairs, list) or any(
            not isinstance(pair, dict)
            or not all(
                isinstance(pair.get(k), str) and pair[k].strip() and pair[k].isprintable()
                for k in ("title", "body")
            )
            for pair in pairs
        ):
            raise ValueError("invalid_pair")
    lib.prepare_rotation(db)
    return lib.accept(db, row, _edition2(batch), time.time(), imported=True)


def _job(db, row, starter):
    staged = lib.staged_pools(db, row["id"])
    current = {p: json.loads(staged.get(p, row[p])) for p in lib.PLATFORMS}
    counts = {}
    for p in lib.PLATFORMS:
        if starter:
            # A legacy side already in service counts towards the ten. If
            # only one channel is short, spend this turn on that channel.
            counts[p] = max(0, lib.STARTER - len(current[p])) if row["n" + p[0]] < lib.STARTER else 0
        else:
            counts[p] = min(100, max(0, row["goal"] - len(current[p])))
    drama = {k: row[k] for k in ("drama_id", "name", "language", "description", "labels")}
    return drama, counts, current


def produce(db):
    from .generator import GenerationError, generate, generate_starters

    now = int(time.time())
    rows, starter = lib.plan_batch(db, now)
    if not rows:
        return 5
    entries = [_job(db, row, starter) for row in rows]
    started = time.monotonic()
    with db:
        lib.put_mark(db, "work_cursor", lib.mark(db, "work_cursor") + 1)
    try:
        if len(entries) > 1:
            batches = generate_starters(entries)
        else:
            batches = [generate(*entries[0]) if any(entries[0][1].values()) else {}]
    except GenerationError as exc:
        if str(exc) != "provider_busy":
            for row in rows:
                lib.accept(db, row, {}, time.time(), str(exc), exc.retry_after)
        log("copy_deferred", ids=[r["id"] for r in rows], reason=str(exc), wait=exc.retry_after)
        if exc.rate_limited or str(exc).startswith("provider_"):
            return max(2, exc.retry_after)
        return 1
    for row, batch, (_, counts, _) in zip(rows, batches, entries):
        count = lib.accept(db, row, _edition2(batch), time.time())
        log(
            "copy_generated",
            id=row["id"],
            language=row["language"],
            starter=starter,
            batch_size=len(rows),
            counts=counts,
            accepted=count,
            seconds=round(time.monotonic() - started, 2),
        )
    return 1


def run(db):
    done = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *args: done.set())
    log("copy_rotation", queued_sides=lib.prepare_rotation(db))
    while not done.is_set():
        try:
            delay = produce(db)
        except Exception as exc:
            log("copy_worker_failure", error=type(exc).__name__)
            delay = 60
        done.wait(delay)


def stats(db):
    data = dict(
        db.execute("""SELECT count(*) dramas,coalesce(sum(min(nf,goal)),0) fb,
        coalesce(sum(min(nt,goal)),0) tt,coalesce(sum(nf>0 AND nt>0),0) both_ready,
        coalesce(sum(nf>=goal AND nt>=goal),0) complete,
        coalesce(sum(nf>=10 AND nt>=10),0) starter_ready,
        coalesce(sum(description='' OR name=''),0) missing_facts,
        coalesce(sum(failures>0),0) waiting,
        (SELECT count(*) FROM wants) pending_lookups FROM dramas""").fetchone()
    )
    data["marks"] = dict(db.execute("SELECT k,v FROM marks"))
    if data["marks"].get("edition2"):
        data["rotation"] = dict(
            db.execute("""
            SELECT count(*) legacy_sides, count(staged) pending_sides,
            count(*)-count(staged) switched_sides FROM copy_rotation""").fetchone()
        )
    data["errors"] = dict(
        db.execute("SELECT last_error,count(*) FROM dramas WHERE failures>0 GROUP BY last_error")
    )
    print(json.dumps(data))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["run", "refresh", "status", "once", "launches"])
    cmd = parser.parse_args().action
    with closing(lib.connect(init=cmd != "status")) as database:
        if cmd == "run":
            run(database)
        elif cmd == "launches":
            scan_launches(database)
        elif cmd == "refresh":
            refresh(database)
        elif cmd == "once":
            lib.prepare_rotation(database)
            produce(database)
        else:
            stats(database)
