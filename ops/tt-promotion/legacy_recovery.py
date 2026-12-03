"""Read back legacy TT publication facts. This process has no post creation endpoint."""
import argparse
from collections import Counter
from contextlib import closing, contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import time
from urllib.parse import urlsplit

NATIVE = "/mnt/data-disk/tt-auto-post-publisher/tt-auto-post.sqlite3"
DISPATCH = "/mnt/data-disk/pipeline-dispatch/dispatch.sqlite3"
ROUTES = "/mnt/data-disk/tt-post-publisher/tt-post.sqlite3"
NODE = "/mnt/data-disk/pipeline-node-cpu/pipeline-dispatch/receipts.sqlite3"
DEFAULT_STATE = "/mnt/data-disk/tt-legacy-receipts"
OPEN = {"reconciling", "unknown", "retry_wait"}
TERMINAL = {"published", "failed", "canceled", "skipped", "no_candidate"}
IDENTITY = ("id", "account_id", "gpu_job_id", "material_id", "content_id", "publish_id", "run_id")
TASK_FIELDS = "id,run_id,account_id,gpu_job_id,material_id,content_id,publish_id,status,claim_phase,claim_token,lease_expires_at_utc,unknown_outcome,error_code"
JOB_FIELDS = "id,source_id,source_key,stage,channel,family,generation,status,error_code,claim_hash,lease_expires_at,node_id,owner_user_id,owner_tenant_key,required_module"


def stamp(epoch=None):
    return datetime.fromtimestamp(time.time() if epoch is None else epoch, timezone.utc).isoformat(timespec="seconds")


def encode(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def connect(path, readonly=True):
    uri = Path(path).resolve().as_uri() + ("?mode=ro" if readonly else "?mode=rw")
    db = sqlite3.connect(uri, uri=True, timeout=5, isolation_level=None)
    db.row_factory = sqlite3.Row
    return db


def attach(db, path, alias, readonly):
    uri = Path(path).resolve().as_uri() + ("?mode=ro" if readonly else "?mode=rw")
    db.execute("ATTACH DATABASE ? AS " + alias, (uri,))


@contextmanager
def books(args, readonly):
    with closing(connect(args.native, readonly)) as db:
        attach(db, args.dispatch, "dispatch", readonly)
        attach(db, args.routes, "routes", readonly)
        db.execute("PRAGMA foreign_keys=ON")
        yield db


def single(db, sql, params):
    row = db.execute(sql, params).fetchone()
    return dict(row) if row else None


def job_for(db, task_id):
    return single(db, "SELECT " + JOB_FIELDS + " FROM dispatch.pipeline_job WHERE source_key=? AND stage='publish'",
                  ("tt:auto:" + str(task_id),))


def no_write_proof(db, task, job, node_path):
    # A generic upstream rejection or a timeout cannot prove no post was created.
    # Before credentials were issued the CPU worker explicitly recorded no write.
    if not job or job["node_id"] != "cpu-main" or job["error_code"] != "tt_account_source_unavailable":
        return None
    if task["publish_id"] or task["error_code"] != job["error_code"] or not Path(node_path).is_file():
        return None
    key = job["source_key"]
    ops = db.execute("SELECT operation_id,operation,generation,request_sha256,checkpoint_json "
                     "FROM pipeline_tt_operation WHERE source_key=? AND stage='publish'", (key,)).fetchall()
    remote = db.execute("SELECT operation_id,operation,generation,request_sha256 FROM dispatch.pipeline_operation "
                        "WHERE job_id=?", (job["id"],)).fetchall()
    if len(ops) != 1 or len(remote) != 1 or tuple(ops[0])[:4] != tuple(remote[0]):
        return None
    op = ops[0]
    if op["operation"] != "tt_initialize_video" or op["checkpoint_json"] or op["generation"] != job["generation"]:
        return None
    deliveries = db.execute("SELECT delivery_id,request_sha256 FROM dispatch.pipeline_delivery "
                            "WHERE job_id=? AND generation=?", (job["id"], job["generation"])).fetchall()
    with closing(connect(node_path)) as node:
        for delivery in deliveries:
            row = node.execute("SELECT payload FROM receipt_outbox WHERE id=? AND route='jobs/fail' "
                               "AND acked_at IS NOT NULL", (delivery["delivery_id"],)).fetchone()
            if not row or hashlib.sha256(row[0].encode()).hexdigest() != delivery["request_sha256"]:
                continue
            receipt = json.loads(row[0])
            if (receipt.get("unknown_outcome") is False and receipt.get("job_id") == job["id"]
                    and receipt.get("generation") == job["generation"] and receipt.get("node_id") == job["node_id"]
                    and receipt.get("error_code") == job["error_code"] and receipt.get("receipt_id") == delivery["delivery_id"]):
                return dict(target="failed", basis="credential_not_issued", reason=job["error_code"],
                            operation=op["operation_id"], operation_sha=op["request_sha256"],
                            receipt=delivery["delivery_id"], receipt_sha=delivery["request_sha256"])
    return None


def tiktok(token, route, body, fields=""):
    import requests
    endpoints = {"status": "post/publish/status/fetch", "video": "video/query"}
    response = requests.post("https://open.tiktokapis.com/v2/" + endpoints[route] + "/",
                             params={"fields": fields} if fields else {},
                             headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"},
                             json=body, allow_redirects=False, timeout=(4, 12))
    result = response.json()
    error = result.get("error") or {}
    if response.status_code != 200 or error.get("code") != "ok":
        raise ValueError("TikTok readback: " + re.sub(r"[^a-zA-Z0-9_-]", "", str(error.get("code", response.status_code)))[:100])
    return result["data"], str(error.get("log_id") or "")


def official(task, source):
    with source.publish_credentials(task["account_id"]) as credentials:
        token = credentials.reveal_access_token()
        data, log = tiktok(token, "status", {"publish_id": task["publish_id"]})
        state = data.get("status")
        fact = dict(basis="platform_status", status=state, log_id=log, downloaded_bytes=data.get("downloaded_bytes"))
        if state == "FAILED" and log:
            return dict(fact, target="failed", reason=str(data.get("fail_reason") or "platform_failed")[:180])
        if state != "PUBLISH_COMPLETE" or not log:
            return fact
        ids = data.get("publicaly_available_post_id") or data.get("publicly_available_post_id") or []
        ids = [str(n) for n in ids if re.fullmatch(r"[1-9]\d{6,19}", str(n))]
        fact.update(target="published", video_ids=ids)
        if len(ids) != 1:
            return dict(fact, reason="original_video_metadata_pending")
        video_id = ids[0]
        try:
            detail, vlog = tiktok(token, "video", {"filters": {"video_ids": ids}}, "id,create_time,share_url")
        except Exception:
            # The platform has already confirmed publication under the exact receipt.
            return dict(fact, reason="original_video_metadata_pending")
        for v in detail.get("videos", ()):
            url = urlsplit(v.get("share_url") or "")
            when = v.get("create_time")
            if (str(v.get("id")) == video_id and url.scheme == "https" and url.netloc == "www.tiktok.com"
                    and re.fullmatch(r"/@[a-zA-Z0-9._-]+/video/" + video_id + r"/?", url.path)
                    and type(when) is int and 0 < when <= time.time() + 60):
                return dict(fact, target="published", published_at=stamp(when), video_id=video_id,
                            publish_url="https://www.tiktok.com" + url.path, video_log_id=vlog)
        return dict(fact, reason="original_video_metadata_pending")


def account_source():
    from features.tt_posts.service import MySQLSnapshotAccountRepository, SnapshotMySQLConfig
    return MySQLSnapshotAccountRepository(SnapshotMySQLConfig.from_env(os.environ)).as_account_source()


def identity(task, job):
    result = {k: task[k] for k in IDENTITY}
    if job:
        result.update(job_id=job["id"], generation=job["generation"])
    return result


def audit_db(directory):
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    c = sqlite3.connect(str(directory / "audit.sqlite3"), timeout=10)
    c.row_factory = sqlite3.Row
    c.executescript("""
        CREATE TABLE IF NOT EXISTS observed(
          task_id INTEGER PRIMARY KEY, identity TEXT NOT NULL, fact TEXT NOT NULL, next_at REAL NOT NULL,
          checked_at TEXT NOT NULL, applied_at TEXT, before_image TEXT, last_error TEXT NOT NULL DEFAULT '');
        CREATE TABLE IF NOT EXISTS outcomes(
          task_id INTEGER PRIMARY KEY, identity TEXT NOT NULL, fact TEXT NOT NULL, recorded_at TEXT NOT NULL);
    """)
    return c


def plan(args, audit, source_factory=account_source):
    source = None
    counts = Counter()
    checked = 0
    with books(args, True) as db:
        enrich = [r[0] for r in audit.execute("SELECT task_id FROM observed WHERE applied_at IS NOT NULL "
                  "AND json_extract(fact,'$.target')='published' AND json_extract(fact,'$.published_at') IS NULL AND next_at<=? "
                  "ORDER BY next_at LIMIT ?", (time.time(), args.limit))]
        more = " OR id IN (" + ",".join("?" * len(enrich)) + ")" if enrich else ""
        rows = db.execute("SELECT " + TASK_FIELDS + " FROM tt_auto_task WHERE "
                          "status IN ('unknown','reconciling') OR (status='retry_wait' AND claim_phase='reconcile') "
                          + more + " ORDER BY id", enrich).fetchall()
        for task in rows:
            if checked >= args.limit:
                break
            job = job_for(db, task["id"])
            if (task["id"] not in enrich and not args.include_native and task["publish_id"]
                    and (not job or not job["generation"])):
                continue  # Original GPU executor already has an active receipt-only reader.
            key = encode(identity(task, job))
            old = audit.execute("SELECT * FROM observed WHERE task_id=?", (task["id"],)).fetchone()
            if task["id"] not in enrich and old and old["identity"] == key and (old["applied_at"] or (
                    old["next_at"] > time.time() and not args.refresh) or json.loads(old["fact"]).get("target")):
                continue
            if task["claim_token"] and task["lease_expires_at_utc"] > stamp() and not task["publish_id"]:
                continue
            checked += 1
            try:
                if task["publish_id"]:
                    source = source or source_factory()
                    fact = official(task, source)
                else:
                    fact = no_write_proof(db, task, job, args.node)
                    if not fact:
                        fact = dict(basis="unresolved_init", reason=task["error_code"],
                                    node=job["node_id"] if job else "", outcome="unknown")
            except Exception as error:
                reason = getattr(error, "code", "") or (str(error) if type(error) is ValueError and str(error).startswith("TikTok readback: ") else type(error).__name__)
                fact = dict(basis="read_error", reason=reason)
            interval = 86400 if fact["basis"] == "unresolved_init" else 7200
            if task["id"] in enrich and not fact.get("published_at"):
                with audit:
                    audit.execute("UPDATE observed SET next_at=?,checked_at=?,last_error=? WHERE task_id=?",
                                  (time.time()+interval, stamp(), str(fact.get("reason") or fact.get("status") or fact["basis"])[:200], task["id"]))
                counts["original_video_metadata_pending"] += 1
                continue
            with audit:
                audit.execute("""INSERT INTO observed(task_id,identity,fact,next_at,checked_at) VALUES(?,?,?,?,?)
                    ON CONFLICT(task_id) DO UPDATE SET identity=excluded.identity,fact=excluded.fact,
                    next_at=excluded.next_at,checked_at=excluded.checked_at,applied_at=NULL,last_error=''""",
                              (task["id"], key, encode(fact), time.time() + interval, stamp()))
            counts[fact.get("target") or fact.get("status") or fact["basis"]] += 1
    return counts


def event(db, task, kind, old, new, now, details, run_only=False):
    db.execute("INSERT INTO tt_auto_event(run_id,task_id,event_type,from_status,to_status,message,details_json,created_at) "
               "VALUES(?,?,?,?,?,?,?,?)", (task["run_id"], None if run_only else task["id"], kind, old, new,
                                          "", encode(details), now))


def finish_run(db, task, now):
    states = [r[0] for r in db.execute("SELECT status FROM tt_auto_task WHERE run_id=?", (task["run_id"],))]
    if not states or any(s not in TERMINAL for s in states):
        return
    old = db.execute("SELECT status FROM tt_auto_run WHERE id=?", (task["run_id"],)).fetchone()[0]
    if old not in ("queued", "running"):
        return
    failed = sum(s in ("failed", "canceled") for s in states)
    new = "failed" if failed == len(states) else ("partial_failed" if failed else "completed")
    db.execute("UPDATE tt_auto_run SET status=?,finished_at_utc=CASE WHEN finished_at_utc='' THEN ? ELSE finished_at_utc END,"
               "updated_at=? WHERE id=?", (new, now, now, task["run_id"]))
    event(db, task, "run_status_changed", old, new, now, {}, run_only=True)


def converge(db, task, job, route, fact, now):
    target, key = fact["target"], "tt:auto:" + str(task["id"])
    evidence = dict(status=target, source_key=key, source_id=str(task["id"]), publish_id=task["publish_id"],
                    historical=True, **{k: v for k, v in fact.items() if k not in ("target", "status")})
    published_at = fact.get("published_at", "")
    changed = task["status"] != target
    if changed:
        db.execute("""UPDATE tt_auto_task SET status=?,unknown_outcome=0,claim_phase='',claim_worker='',claim_token='',
                   lease_expires_at_utc='',next_attempt_at_utc='',error_code=?,error_message=?,updated_at=?,finished_at_utc=?,
                   published_at_utc=CASE WHEN ?<>'' THEN ? ELSE published_at_utc END,
                   publish_url=CASE WHEN ?<>'' THEN ? ELSE publish_url END WHERE id=?""",
                   (target, "" if target == "published" else fact.get("reason", "tt_auto_remote_publish_failed"),
                    "" if target == "published" else fact["basis"], now, now, published_at, published_at,
                    fact.get("publish_url", ""), fact.get("publish_url", ""), task["id"]))
        event(db, task, "legacy_receipt_settled", task["status"], target, now, evidence)
    elif target == "published" and published_at:
        db.execute("UPDATE tt_auto_task SET published_at_utc=CASE WHEN published_at_utc='' THEN ? ELSE published_at_utc END,"
                   "publish_url=CASE WHEN publish_url='' THEN ? ELSE publish_url END WHERE id=?",
                   (published_at, fact.get("publish_url", ""), task["id"]))
    db.execute("UPDATE tt_auto_material_ledger SET last_task_status=?,updated_at=? WHERE task_id=? AND last_task_status<>?",
               (target, now, task["id"], target))
    if route:
        db.execute("""UPDATE routes.tt_post_code_route SET state=?,updated_at=?,
                   published_at=CASE WHEN published_at='' AND ?<>'' THEN ? ELSE published_at END WHERE queue_id=?
                   AND (state<>? OR (published_at='' AND ?<>''))""",
                   (target, now, published_at, published_at, route["queue_id"], target, published_at))
    if job:
        if target == "published":
            db.execute("""INSERT INTO dispatch.pipeline_publication(source_key,job_id,channel,owner_user_id,
                       owner_tenant_key,required_module,node_id,publish_id,published_at,proof_json) VALUES(?,?,?,?,?,?,?,?,?,?)
                       ON CONFLICT(source_key) DO UPDATE SET published_at=excluded.published_at,
                       proof_json=excluded.proof_json WHERE pipeline_publication.published_at='' AND excluded.published_at<>''""",
                       (key, job["id"], "tt", job["owner_user_id"], job["owner_tenant_key"], job["required_module"],
                        job["node_id"], task["publish_id"], published_at, encode(evidence)))
        if job["status"] != target:
            db.execute("UPDATE dispatch.pipeline_job SET status=?,source_status=?,canonical_receipt=?,error_code=?,error_message='',"
                       "finished_at=?,updated_at=? WHERE id=?",
                       (target, target, encode(evidence), "" if target == "published" else fact["reason"], now, now, job["id"]))
            db.execute("INSERT INTO dispatch.pipeline_event(job_id,event_type,details_json,created_at) VALUES(?,?,?,?)",
                       (job["id"], "canonical_reconciled", encode(evidence), now))
        # Only this confirmed terminal generation, never another task's reservations.
        db.execute("DELETE FROM dispatch.pipeline_resource WHERE job_id=? AND generation=?", (job["id"], job["generation"]))
        db.execute("DELETE FROM dispatch.pipeline_legacy_resource WHERE job_id=?", (job["id"],))
    finish_run(db, task, now)


def apply_one(db, audit, row, node_path):
    key, fact = json.loads(row["identity"]), json.loads(row["fact"])
    target, task_id = fact["target"], key["id"]
    task = single(db, "SELECT * FROM tt_auto_task WHERE id=?", (task_id,))
    job = job_for(db, task_id)
    if not task or identity(task, job) != key or target not in ("published", "failed"):
        raise ValueError("identity_changed")
    if job and (job["status"] not in ("unknown", "legacy_running", target) or job["source_id"] != str(task_id)
                or job["channel"] != "tt" or job["family"] != "auto"):
        raise ValueError("coordinator_job_changed")
    now = stamp()
    if (task["status"] not in OPEN | {target} or (task["status"] == "retry_wait" and task["claim_phase"] != "reconcile")
            or (task["claim_token"] and task["lease_expires_at_utc"] > now)):
        raise ValueError("native_state_changed")
    if job and job["lease_expires_at"] and job["lease_expires_at"] > now:
        raise ValueError("coordinator_lease_active")
    if task["publish_id"]:
        freezes = db.execute("SELECT json_extract(checkpoint_json,'$.publish_id') FROM pipeline_tt_operation "
                             "WHERE source_key=? AND stage='publish' AND checkpoint_json<>''",
                             ("tt:auto:" + str(task_id),)).fetchall()
        if any(r[0] and r[0] != task["publish_id"] for r in freezes):
            raise ValueError("original_publish_id_changed")
    if target == "published" and task["publish_url"] and fact.get("publish_url") and task["publish_url"] != fact["publish_url"]:
        raise ValueError("platform_video_changed")
    if fact["basis"] == "credential_not_issued" and task["status"] != target:
        if no_write_proof(db, task, job, node_path) != fact:
            raise ValueError("negative_proof_changed")
    ledger = single(db, "SELECT * FROM tt_auto_material_ledger WHERE task_id=?", (task_id,))
    if task["material_id"] and (not ledger or str(ledger["material_id"]) != str(task["material_id"]) or ledger["run_id"] != task["run_id"]):
        raise ValueError("material_binding_changed")
    route = single(db, "SELECT * FROM routes.tt_post_code_route WHERE queue_id=?", (7000000000000000000 + task_id,))
    if not route and re.search(r"【[A-Z0-9]{4}】", task["caption"] or ""):
        raise ValueError("original_code_route_missing")
    if route and (str(route["content_id"]) != str(task["content_id"]) or str(route["code"]) not in task["caption"]
                  or (route["state"] == "published" and target != "published")):
        raise ValueError("route_binding_changed")
    publication = single(db, "SELECT * FROM dispatch.pipeline_publication WHERE source_key=?", ("tt:auto:" + str(task_id),))
    if publication and (not job or target != "published" or publication["publish_id"] != task["publish_id"] or publication["job_id"] != job["id"]):
        raise ValueError("publication_binding_changed")
    if not row["before_image"]:
        job_before = single(db, "SELECT id,status,source_status,canonical_receipt,error_code,error_message,updated_at,finished_at "
                            "FROM dispatch.pipeline_job WHERE id=?", (job["id"],)) if job else None
        before = dict(task={k: task[k] for k in ("status", "published_at_utc", "publish_url", "finished_at_utc", "error_code",
                      "error_message", "updated_at", "unknown_outcome", "claim_phase", "next_attempt_at_utc",
                      "claim_worker", "claim_token", "lease_expires_at_utc")}, job=job_before,
                      material=ledger, publication=publication,
                      route={k: route[k] for k in ("queue_id", "code", "state", "published_at", "updated_at")} if route else None,
                      run=single(db, "SELECT id,status,finished_at_utc,updated_at FROM tt_auto_run WHERE id=?", (task["run_id"],)),
                      resources=[dict(r) for r in db.execute("SELECT * FROM dispatch.pipeline_resource WHERE job_id=?", (job["id"],))] if job else [],
                      legacy_resources=[dict(r) for r in db.execute("SELECT * FROM dispatch.pipeline_legacy_resource WHERE job_id=?", (job["id"],))] if job else [])
        with audit:
            audit.execute("UPDATE observed SET before_image=? WHERE task_id=?", (encode(before), task_id))
    converge(db, task, job, route, fact, now)


def apply(args, audit):
    counts = Counter()
    rows = audit.execute("SELECT * FROM observed WHERE applied_at IS NULL AND json_extract(fact,'$.target') IN ('published','failed') ORDER BY task_id").fetchall()
    with books(args, False) as db:
        for row in rows:
            try:
                db.execute("BEGIN IMMEDIATE")
                apply_one(db, audit, row, args.node)
                db.commit()
            except (ValueError, sqlite3.Error) as error:
                db.rollback()
                counts["deferred"] += 1
                with audit:
                    audit.execute("UPDATE observed SET last_error=? WHERE task_id=?", (str(error)[:200], row["task_id"]))
                continue
            with audit:
                audit.execute("UPDATE observed SET applied_at=?,last_error='' WHERE task_id=?", (stamp(), row["task_id"]))
                audit.execute("INSERT INTO outcomes VALUES(?,?,?,?) ON CONFLICT(task_id) DO UPDATE SET "
                              "fact=excluded.fact,recorded_at=excluded.recorded_at",
                              (row["task_id"], row["identity"], row["fact"], stamp()))
            counts[json.loads(row["fact"])["target"]] += 1
    return counts


def main():
    import fcntl
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("command", choices=("plan", "apply", "run"))
    p.add_argument("--state-dir", type=Path, default=Path(DEFAULT_STATE))
    p.add_argument("--native", default=NATIVE)
    p.add_argument("--dispatch", default=DISPATCH)
    p.add_argument("--routes", default=ROUTES)
    p.add_argument("--node", default=NODE)
    p.add_argument("--limit", type=int, default=60)
    p.add_argument("--include-native", action="store_true")
    p.add_argument("--refresh", action="store_true")
    args = p.parse_args()
    os.umask(0o077)
    args.state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (args.state_dir / "run.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print('{"already_running":true}')
            return 0
        with closing(audit_db(args.state_dir)) as audit:
            result = {}
            if args.command in ("plan", "run"):
                result["plan"] = dict(plan(args, audit))
            if args.command in ("apply", "run"):
                result["apply"] = dict(apply(args, audit))
            print(encode(result))
            return 1 if result.get("apply", {}).get("deferred") else 0


if __name__ == "__main__":
    sys.exit(main())
