"""Submit one native drama resource pool per template and daily increment."""
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
from contextlib import closing
from datetime import date, datetime, timedelta, timezone

ROOT = Path("/mnt/data-disk/mobo-recommend-hit/state")
TEMPLATES = {"fb": 9, "x": 9000000000005}
OPERATOR = "892fd2e8"  # creator of both selected templates
ADMIN = Path("/root/drama_material_service/data/drama_material_jobs.sqlite3")
FB = Path("/mnt/data-disk/fb-auto-post-publisher/fb-auto-post.sqlite3")
TAG = Path("/mnt/data-disk/x-tag-publisher")
X = TAG / "auto/x-auto-post.sqlite3"
SUB = TAG / "submissions/queue.sqlite3"
BJ = timezone(timedelta(hours=8))
BAD = {"failed", "rejected", "unknown", "sending", "conflict"}
# These FB preconditions fail before the native transaction can create a slot.
NO_SLOT = {"fb_auto_live_gate_closed", "fb_auto_prebuild_gate_closed",
           "fb_auto_version_conflict", "fb_auto_post_service_not_configured"}


class Problem(Exception):
    pass


def require(value, code):
    if not value:
        raise Problem(code)


def safe_error(exc):
    code = str(exc) if isinstance(exc, Problem) else str(getattr(exc, "code", type(exc).__name__))
    return code if re.fullmatch(r"[a-zA-Z0-9_]{1,80}", code) else type(exc).__name__


def day_now():
    return datetime.now(BJ).date().isoformat()


def read(db, sql, params=()):
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True, timeout=8)) as con:
        con.row_factory = sqlite3.Row
        return [dict(r) for r in con.execute(sql, params)]


def one(*args):
    rows = read(*args)
    require(len(rows) == 1, "identity_missing_or_ambiguous")
    return rows[0]


def operator(nav):
    user = one(ADMIN, """SELECT tenant_key,user_id,name,role,status FROM drama_admin_user
                         WHERE user_id=?""", (OPERATOR,))
    require(user.pop("status") == "active" and user["role"] == "admin" and user["tenant_key"],
            "operator_inactive")
    groups = json.loads(Path("/usr/share/nginx/html/navigation.json").read_text(encoding="utf-8-sig"))
    require(any(item.get("key") == nav and item.get("enabled") is not False
                for group in groups if group.get("enabled") is not False
                for item in group.get("items", [])), "permission_unavailable")
    return user


def profile(lane):
    from features.material_products import MOBO_PRODUCTS
    fb = lane == "fb"
    user = operator("fbAutoPublishTemplates" if fb else "xTagAutoPublishTemplates")
    if fb:
        template = one(FB, """SELECT t.created_by,t.owner_user_id,t.current_version,v.config_json
            FROM fb_auto_template t JOIN fb_auto_template_version v
            ON v.template_id=t.id AND v.version=t.current_version WHERE t.id=? AND t.status!='deleted'""",
                       (TEMPLATES[lane],))
        require(template["created_by"] == user["user_id"] and str(template["owner_user_id"]) == "248",
                "fb_owner_changed")
        actor = dict(user_id=user["user_id"], name=user["name"], is_admin=True,
                     owner_user_id=str(template["owner_user_id"]))
    else:
        template = one(X, """SELECT t.created_by_user_id,t.created_by_tenant_key,t.current_version,v.config_json
            FROM x_auto_template t JOIN x_auto_template_version v
            ON v.template_id=t.id AND v.version=t.current_version
            WHERE t.id=? AND coalesce(t.deleted_at_utc,'')=''""", (TEMPLATES[lane],))
        require(template["created_by_user_id"] == user["user_id"]
                and template["created_by_tenant_key"] == user["tenant_key"], "x_owner_changed")
        actor = {k: user[k] for k in ("tenant_key", "user_id", "name")}
    cfg = json.loads(template["config_json"])
    products = {s.casefold() for s in cfg["material_products"]}
    require("moboreels" in products and products <= MOBO_PRODUCTS, "template_product_changed")
    if fb:
        require("{{m_url}}" in cfg["message_template"], "fb_link_changed")
    return actor, template["current_version"]


def receipt_rows(lane, day, key=None):
    """Read either today's native submissions or one exact operation, including lost replies."""
    start = datetime.combine(date.fromisoformat(day), datetime.min.time(), BJ).astimezone(timezone.utc)
    end = start + timedelta(days=1)
    tid = TEMPLATES[lane]
    if lane == "fb":
        prefix = "manual:candidate-pool:"
        sql = """SELECT id,status AS state,run_id,slot_key,candidate_json,error_code
                 FROM fb_auto_due_slot WHERE template_id=? AND """
        if key:
            rows = read(FB, sql + "slot_key=?", (tid, prefix + key))
        else:
            rows = read(FB, sql + """slot_key GLOB 'manual:candidate-pool:*'
                AND created_at_utc>=? AND created_at_utc<?""", (tid, start.isoformat(), end.isoformat()))
    else:
        sql = """SELECT id,state,run_id,operation,owner,request FROM submission WHERE template_id=? AND """
        if key:
            rows = read(SUB, sql + "operation=?", (tid, key))
        else:
            rows = read(SUB, sql + "created>=? AND created<?", (tid, start.timestamp(), end.timestamp()))
    result = {}
    for row in rows:
        if lane == "fb":
            frozen = json.loads(row["candidate_json"])
            req = frozen["request"]
            owner = frozen["actor"]["user_id"]
            op = row["slot_key"][len(prefix):]
            valid = req.get("operation_id") == op
        else:
            req = json.loads(row["request"])
            owner, op = row["owner"], row["operation"]
            valid = req.get("idempotency_key") == op and req.get("confirmed") is True
        pool = req.get("candidate_pool", {})
        if pool.get("kind") != "drama" or pool.get("id_type") != "resource_id":
            require(not key and not op.startswith("mobo-rec-"), "operation_pool_conflict")
            continue
        require(valid and op not in result, "operation_key_conflict")
        result[op] = dict(ids=pool["ids"], version=req["expected_version"], owner=owner,
                          state=row["state"], receipt=row["id"], run=row["run_id"],
                          error=row.get("error_code") or "")
    return result


def operation(lane, day, ids):
    digest = hashlib.sha256(json.dumps(sorted(ids), separators=(",", ":")).encode()).hexdigest()
    return "mobo-rec-%s-%s-%s-%s" % (day.replace("-", ""), lane, TEMPLATES[lane], digest[:24])


def ledger(lane, write):
    path = ROOT / (lane + ".sqlite3")
    if not write and not path.exists():
        return None
    con = sqlite3.connect(path.as_uri() + ("?mode=rwc" if write else "?mode=ro"), uri=True)
    if write:
        con.execute("""CREATE TABLE IF NOT EXISTS batches(
            op TEXT PRIMARY KEY, day TEXT NOT NULL, origin TEXT NOT NULL, record TEXT NOT NULL,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)""")
    return con


def save(con, day, op, origin, row):
    with con:
        con.execute("""INSERT INTO batches(op,day,origin,record) VALUES(?,?,?,?)
             ON CONFLICT(op) DO UPDATE SET record=excluded.record,updated_at=CURRENT_TIMESTAMP
             WHERE batches.day=excluded.day AND batches.record!=excluded.record""",
                    (op, day, origin, json.dumps(row, sort_keys=True)))


def merge_record(old, native):
    if not native:
        if old["state"] == "sending":
            return dict(old, state="unknown", error="receipt_missing")
        return old
    if (any(old[k] != native[k] for k in ("ids", "version", "owner"))
            or any(old.get(k) and old[k] != native[k] for k in ("receipt", "run"))):
        return dict(old, state="conflict", error="receipt_mismatch")
    return native


def reconcile(con, lane, day, write):
    native = receipt_rows(lane, day)
    known = {}
    if con is not None:
        # Continue to read late receipts across midnight, never enqueue yesterday's work.
        for op, dated, origin, raw in con.execute("SELECT op,day,origin,record FROM batches").fetchall():
            old = json.loads(raw)
            if dated == day:
                match = native.pop(op, None)
            elif old["state"] in ("sending", "unknown", "queued", "processing", "retry", "pending", "preparing"):
                match = receipt_rows(lane, dated, op).get(op)
            else:
                continue
            row = merge_record(old, match)
            if write and old != row:
                save(con, dated, op, origin, row)
            if dated == day:
                known[op] = row
            elif row["state"] in BAD:
                print(json.dumps(dict(lane=lane, day=dated, op=op, state=row["state"])), flush=True)
    for op, row in native.items():
        # Also count a same-day operator submission, including the launch-day batches.
        known[op] = row
        if write:
            save(con, day, op, "native", row)
    return known


def remaining(ids, known):
    covered = {i for row in known.values() if row["state"] != "not_accepted" for i in row["ids"]}
    return [i for i in dict.fromkeys(ids) if i not in covered]


def sender(lane, actor):
    if lane == "x":
        from features.x_tag_publish.submissions import Submissions
        require(SUB.is_file(), "missing_submission_queue")
        store = Submissions(SUB)
        return lambda data: store.accept(TEMPLATES[lane], data, actor)
    from features.fb_auto_posts.client import FB_AUTO_ADMIN_PREFIX, request_admin
    from features.moboreels_library.settings import read_env_file
    env = read_env_file("/etc/fb-auto-post-app.env")
    require(env.get("FB_AUTO_POST_INTERNAL_TOKEN"), "fb_unavailable")
    path = "%s/templates/%s/run-now" % (FB_AUTO_ADMIN_PREFIX, TEMPLATES[lane])
    return lambda data: request_admin("POST", path, payload=dict(data, _actor=actor), environ=env)


def payload(lane, version, op, ids):
    from features.publish_candidate_pool import normalize
    pool = normalize(dict(kind="drama", id_type="resource_id", ids=ids))
    body = dict(candidate_pool=pool, expected_version=version)
    if lane == "x":
        return dict(body, idempotency_key=op, confirmed=True)
    return dict(body, operation_id=op)


def dispatch(con, lane, day, op, data, send):
    require(day == day_now(), "day_changed")
    planned = dict(ids=data["candidate_pool"]["ids"], version=data["expected_version"],
                   owner=OPERATOR, state="sending", run=None, receipt=None, error="")
    # Persist before crossing either owner boundary. A crash/timeout retains this
    # reservation. Only the original, matching owner receipt may resolve it.
    with con:
        con.execute("BEGIN IMMEDIATE")
        previous = con.execute("SELECT record FROM batches WHERE op=?", (op,)).fetchone()
        require(not previous or json.loads(previous[0])["state"] == "not_accepted", "already_reserved")
        con.execute("""INSERT INTO batches(op,day,origin,record) VALUES(?,?,?,?)
                     ON CONFLICT(op) DO UPDATE SET record=excluded.record,updated_at=CURRENT_TIMESTAMP""",
                    (op, day, "automatic", json.dumps(planned, sort_keys=True)))
    error = ""
    rejected = False
    try:
        send(data)
    except Exception as exc:
        error = safe_error(exc)
        # X accept is a synchronous local SQLite transaction. On rollback there
        # is no outstanding writer. FB transport errors are never treated this way.
        rejected = ((lane == "fb" and error in NO_SLOT)
                    or (lane == "x" and isinstance(exc, sqlite3.OperationalError)))
    native = receipt_rows(lane, day, op).get(op)
    row = merge_record(planned, native)
    if not native and error:
        row["error"] = error
        if rejected:
            row["state"] = "not_accepted"
    save(con, day, op, "automatic", row)
    return row


def progress(lane, run):
    if not run:
        return {}
    db, table = (FB, "fb_auto_task") if lane == "fb" else (X, "x_auto_task")
    rows = read(db, f"""SELECT status,count(*) n FROM {table}
                         WHERE template_id=? AND run_id=? GROUP BY status""", (TEMPLATES[lane], run))
    return {row["status"]: row["n"] for row in rows}


def process(action, lane, snapshot, con):
    day = snapshot["day"]
    write = action in ("run", "reconcile")
    known = reconcile(con, lane, day, write)
    skipped, pending, submitted = [], [], []
    if action in ("run", "preview"):
        from features.hit_drama_target import identifier
        actor, version = profile(lane)
        for code in remaining(snapshot["eligible"], known):
            try:
                pending.append(identifier("resource_id", code))
            except ValueError:
                skipped.append(code)
        if pending or action == "preview":
            send = sender(lane, actor)
        # Preview validates the real payload even when all IDs were already covered.
        if action == "preview" and not pending:
            sample = [v for v in snapshot["eligible"] if v not in skipped][:200]
            if sample:
                payload(lane, version, operation(lane, day, sample), sample)
        while pending and action == "run":
            # Recheck manual submissions after imports/preflight and between native pools.
            known = reconcile(con, lane, day, True)
            pending = remaining(pending, known)
            if not pending:
                break
            ids, pending = pending[:200], pending[200:]
            op = operation(lane, day, ids)
            body = payload(lane, version, op, ids)
            known[op] = dispatch(con, lane, day, op, body, send)
            submitted.append(op)
        if action == "preview":
            for start in range(0, len(pending), 200):
                ids = pending[start:start + 200]
                payload(lane, version, operation(lane, day, ids), ids)
    reports = []
    for op, row in known.items():
        report = dict(state=row["state"], receipt=row["receipt"], run=row["run"],
                      count=len(row["ids"]), version=row["version"], error=row["error"])
        if action in ("preview", "status"):
            report.update(ids=row["ids"], tasks=progress(lane, row["run"]))
        reports.append(report)
    result = dict(day=day, lane=lane, template=TEMPLATES[lane], action=action,
                  batches=reports, submitted=submitted, preview_ids=pending, invalid=skipped)
    print(json.dumps(result), flush=True)
    return int(any(row["state"] in BAD or (op in submitted and row["state"] == "not_accepted")
                   for op, row in known.items()))


def main():
    os.umask(0o077)
    action, lane = sys.argv[1:]
    require(action in ("run", "preview", "status", "reconcile") and lane in TEMPLATES, "invalid_action")
    sys.path.insert(0, "/opt/fb-auto-post/current" if lane == "fb" else "/opt/x-tag-publisher/current")
    con = None
    try:
        snapshot = json.load(sys.stdin)
        require(snapshot["day"] == day_now(), "day_changed")
        con = ledger(lane, action in ("run", "reconcile"))
        return process(action, lane, snapshot, con)
    except Exception as exc:
        print(json.dumps(dict(lane=lane, error=safe_error(exc))), flush=True)
        return 1
    finally:
        if con is not None:
            con.close()


if __name__ == "__main__":
    sys.exit(main())
