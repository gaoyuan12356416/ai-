"""Owner-scoped handoff of verified Mobo edits to the two native material-pool entry points."""

import argparse
import json
import os
import re
import sqlite3
import subprocess
import sys
from contextlib import closing
from datetime import timedelta
from pathlib import Path

from common import APP, EDITOR, LIVE, ROOT, load, now, require, save, service_settings
from cut_report import slots

FB = 9
X = 9000000000008
USER = "892fd2e8"
FDB = Path("/mnt/data-disk/fb-auto-post-publisher/fb-auto-post.sqlite3")
TAG = Path("/mnt/data-disk/x-tag-publisher")
XDB = TAG / "auto/x-auto-post.sqlite3"
POSTS = TAG / "posts.sqlite3"
SUB = TAG / "submissions/queue.sqlite3"
FBROOT = Path("/opt/fb-auto-post/current")
XROOT = Path("/opt/x-tag-publisher/current")


def rows(db, sql, params=()):
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True, timeout=15)) as con:
        con.row_factory = sqlite3.Row
        return [dict(r) for r in con.execute(sql, params)]


def single(db, sql, params=()):
    items = rows(db, sql, params)
    require(len(items) == 1, "owner or template missing or ambiguous")
    return items[0]


def profile(lane):
    user = single(
        LIVE / "data/drama_material_jobs.sqlite3",
        "select user_id,name,tenant_key,role,status from drama_admin_user where user_id=?",
        (USER,),
    )
    require(
        user["status"] == "active" and user["role"] == "admin" and user["tenant_key"],
        "operator inactive or scope changed",
    )
    actor = {"user_id": user["user_id"], "name": user["name"]}
    if lane == "fb":
        row = single(
            FDB,
            """select t.*,v.config_json from fb_auto_template t join fb_auto_template_version v
            on v.template_id=t.id and v.version=t.current_version where t.id=? and t.status!='deleted'""",
            (FB,),
        )
        cfg = json.loads(row["config_json"])
        require(
            row["created_by"] == USER
            and str(row["owner_user_id"]) == str(EDITOR)
            and row["name"] == "moboreels高热池子"
            and set(cfg["group_ids"]) == {"63", "72"}
            and "{{m_url}}" in cfg["message_template"]
            and "{{url}}" not in cfg["message_template"],
            "FB template identity or link changed",
        )
        actor.update(owner_user_id=str(row["owner_user_id"]), is_admin=user["role"] == "admin")
    else:
        row = single(
            XDB,
            """select t.*,v.config_json from x_auto_template t join x_auto_template_version v
            on v.template_id=t.id and v.version=t.current_version where t.id=? and coalesce(t.deleted_at_utc,'')=''""",
            (X,),
        )
        require(
            row["created_by_user_id"] == USER
            and row["created_by_tenant_key"] == user["tenant_key"]
            and row["name"] == "mobo自动发布",
            "X template identity changed",
        )
        actor.update(tenant_key=user["tenant_key"])
        cfg = json.loads(row["config_json"])
    require(APP in cfg["material_products"], "social MoboReels product missing")
    return actor, row["current_version"]


def batch(d, part):
    meta = load(d / "meta.json")
    if part == "A":
        prior = load(ROOT / "prior.json", {})
        if d.name != "20261215" or prior.get("date") != d.name:
            return []
        data = [(i, str(s["id"]), str(s["sid"])) for i, s in enumerate(prior["items"], 1)]
        require(len(data) == meta.get("prior_today") == 20, "previous ledger mismatch")
        return data
    from director import verdict

    accepted = []
    for s in slots(d):
        if s["state"] != "verified":
            continue
        require(s["receipt"] and verdict(s["qa"], s["mark"]), "review evidence inconsistent")
        accepted.append((int(s["number"]), str(s["material"]), str(s["row"]["sid"])))
    return accepted


def verified(d, part, data):
    # Query in a separate interpreter so the material and publishing services keep their own module roots.
    ids = [mid for _, mid, _ in data]
    require(all(i.isdigit() for i in ids) and 0 < len(ids) == len(set(ids)) <= 200, "material scope")
    sql = (
        """select JSON_ARRAY(id,name,remark,video_duration,data_source_id,language,url,content_sign) from DB.ads_custom_source
           where product='社媒moboreel' and is_delete=0 and type=2 and data_source=6 and user_id=248 and id in ("""
        + ",".join(ids)
        + ")"
    )
    cmd = "import sys,json;from common import setup;print(json.dumps(setup().q(sys.stdin.read())))"
    answer = subprocess.run(
        [sys.executable, "-B", "-c", cmd],
        cwd=Path(__file__).resolve().parent,
        input=sql,
        capture_output=True,
        text=True,
        timeout=95,
        check=True,
    )
    facts = {str(x[0]): x[1:] for x in json.loads(answer.stdout)}
    tag = f"CODEX_MOBO_{d.name}_{part}"
    from edit_duration import resolve
    by_mid = {str(s["material"]):s for s in slots(d) if s["state"] == "verified"}
    ok = []
    for no, mid, sid in data:
        if mid not in facts:
            continue
        name, remark, sec, story, lang, url, sign = facts[mid]
        if part == "D":
            s = by_mid.get(mid)
            require(s and s["req"]["url"] == url and s["req"]["content_sign"] == sign,
                    "material URL or content changed")
            sec, origin = resolve(s, sec)
            require(sec is not None, "duration missing before handoff")
        if (
            str(story) == sid
            and name == f"{tag}_{no:02d}_{sid}_{lang}.mp4"
            and remark == f"creator=Codex | batch={tag} | item={no:02d}"
            and float(sec or 0) > 600
        ):
            ok.append(mid)
    return ok


def existing(lane, ids):
    """A confirmed write or any unresolved reservation wins over a fresh placement."""
    if not ids:
        return set()
    placeholder = "(" + ",".join("?" for _ in ids) + ")"
    if lane == "fb":
        tasks = rows(
            FDB,
            """select distinct material_id from fb_auto_task where material_id in """
            + placeholder
            + " and (status!='skipped' or unknown_outcome<>0 or graph_post_id!='')",
            ids,
        )
        tasks += rows(
            FDB, "select distinct material_id from fb_video_task where material_id in " + placeholder, ids
        )
        pending = rows(
            FDB,
            "select candidate_json from fb_auto_due_slot where template_id=? and candidate_json is not null and status in ('pending','preparing')",
            (FB,),
        )
        pools = [
            json.loads(r["candidate_json"])["request"]["candidate_pool"]
            for r in pending
            if r["candidate_json"] not in (None, "", "{}")
        ]
    else:
        # Only the account-unavailable preflight failure before any media or post may be rematched.
        tasks = rows(
            XDB,
            "select distinct material_id from x_auto_task where material_id in "
            + placeholder
            + """ and not (status='failed' and error_code='x_accounts_unavailable' and unknown_outcome=0
                   and publish_attempt_count=0 and coalesce(publish_id,'')='')""",
            ids,
        )
        tasks += rows(
            POSTS,
            """select distinct q.material_id from x_post_queue q left join x_post_publish_log l
                   on l.queue_id=q.id where q.material_id in """
            + placeholder
            + """ and (l.id is null or not (q.status='failed' and l.status='failed'
                    and l.error_code='x_accounts_unavailable' and l.unknown_outcome=0
                    and coalesce(l.x_post_id,'')='' and coalesce(l.x_media_id,'')='' and coalesce(l.x_post_url,'')=''))""",
            ids,
        )
        pending = rows(
            SUB,
            "select request from submission where template_id=? and state in ('queued','processing','retry')",
            (X,),
        )
        pools = [json.loads(r["request"])["candidate_pool"] for r in pending]
    blocked = {str(t["material_id"]) for t in tasks}
    for pool in pools:
        if pool["kind"] == "material":
            blocked.update(map(str, pool["ids"]))
    return blocked & set(ids)


def submit(lane, actor, version, key, ids):
    require(bool(ids), "empty material pool")
    payload = {"expected_version": version, "candidate_pool": {"kind": "material", "ids": ids}}
    if lane == "x":
        from features.x_tag_publish.submissions import Submissions

        require(SUB.is_file(), "X submission store unavailable")
        return Submissions(SUB).accept(X, dict(payload, idempotency_key=key, confirmed=True), actor)
    from features.fb_auto_posts.client import FB_AUTO_ADMIN_PREFIX, request_admin

    return request_admin(
        "POST",
        f"{FB_AUTO_ADMIN_PREFIX}/templates/{FB}/run-now",
        payload=dict(payload, operation_id=key, _actor=actor),
        environ=service_settings("drama-material-api"),
    )


def lookup(lane, key, ids):
    if lane == "x":
        found = rows(
            SUB, "select id,state,template_id,owner,request,run_id from submission where operation=?", (key,)
        )
    else:
        found = rows(
            FDB,
            """select id,status state,template_id,candidate_json,run_id,error_code from fb_auto_due_slot
                         where template_id=? and slot_key=?""",
            (FB, "manual:candidate-pool:" + key),
        )
    if not found:
        return None
    require(len(found) == 1, "ambiguous submission")
    r = found[0]
    if lane == "x":
        req = json.loads(r["request"])
        require(
            r["template_id"] == X and r["owner"] == USER and req["idempotency_key"] == key, "X owner mismatch"
        )
    else:
        frozen = json.loads(r["candidate_json"])
        req = frozen["request"]
        require(frozen["actor"]["user_id"] == USER and req["operation_id"] == key, "FB owner mismatch")
    require(req["candidate_pool"] == {"kind": "material", "ids": ids}, "candidate mismatch")
    return {"plan": r["id"], "state": r["state"], "run": r["run_id"], "error": r.get("error_code") or ""}


def progress(lane, run, ids):
    if not run:
        return {}
    if lane == "x":
        q = rows(
            XDB,
            """select status,material_id,unknown_outcome,publish_id external_id from x_auto_task
                    where run_id=? and template_id=?""",
            (run, X),
        )
    else:
        q = rows(
            FDB,
            """select status,material_id,unknown_outcome,graph_post_id external_id from fb_auto_task
                   where run_id=? and template_id=?""",
            (run, FB),
        )
    from collections import Counter

    assigned = {str(a["material_id"]) for a in q if a["material_id"] and a["status"] != "skipped"}
    require(assigned <= set(ids), "unexpected material in native run")
    posted = [
        a
        for a in q
        if a["external_id"]
        and not a["unknown_outcome"]
        and a["status"] in ("published", "success", "succeeded")
    ]
    return {
        "statuses": dict(Counter(a["status"] for a in q)),
        "assigned": len(assigned),
        "posts": len(posted),
        "published_materials": len({a["material_id"] for a in posted}),
        "unknown": sum(bool(a["unknown_outcome"]) for a in q),
    }


def ready(d, part, sz, clock):
    if not sz:
        return False
    if part == "A" or sz >= load(d / "meta.json")["target"]:
        return True
    yesterday = (clock.date() - timedelta(days=1)).strftime("%Y%m%d")
    return d.name == yesterday and clock.hour >= 8


def board_groups(d, lane, data, clock):
    """Keep original handoffs immutable, including unknown writes. Only new verified IDs can follow."""
    pending = {row[1]: row for row in data}
    require(len(pending) == len(data), "duplicate formal ID")
    groups = []
    prefix = f"handoff-D-{lane}"
    sequence = 0
    for path in sorted(d.glob(prefix + "*.json")):
        suffix = path.stem[len(prefix):]
        if suffix and not re.fullmatch(r"-[0-9]+",suffix):
            continue
        sequence = max(sequence, int(suffix[1:]) if suffix else 1)
        record = load(path)
        frozen = record["ids"] + record["excluded"] + record["invalid"]
        require(set(frozen) <= pending.keys(), "handoff differs from verified board")
        groups.append((suffix, [pending.pop(mid) for mid in frozen]))
    # Native candidate pools accept up to 200 items. A later ranking addition
    # must never replay the already reserved portion, even on lost responses.
    if ready(d, "D", len(data), clock):
        rest = list(pending.values())
        for i in range(0, len(rest), 200):
            sequence += 1
            suffix = "" if sequence == 1 else f"-{sequence}"
            groups.append((suffix, rest[i:i+200]))
    return groups


def process(d, part, lane, action, *, data=None, suffix=""):
    grouped = data is not None
    if not grouped:
        data = batch(d, part)
    clock = now()
    key = f"mobo-cut-{d.name}-{part}-{lane}-{FB if lane == 'fb' else X}-v1{suffix}"
    path = d / f"handoff-{part}-{lane}{suffix}.json"
    record = load(path)
    resumed = record is not None
    if not record and (action == "status" or (not grouped and not ready(d, part, len(data), clock))):
        return {"state": "waiting", "count": len(data)}
    if record is None:
        actor, version = profile(lane)
        ids = verified(d, part, data)
        require(ids, "no verified materials available")
        original = [x[1] for x in data]
        # Detect a pool accepted before this process obtained a response, including the first live batch.
        previous = lookup(lane, key, original)
        blocked = existing(lane, ids) if not previous else set()
        chosen = original if previous else [m for m in ids if m not in blocked]
        record = {
            "key": key,
            "version": version,
            "ids": chosen,
            "excluded": sorted(blocked),
            "invalid": sorted(set(original) - set(ids)),
            "at": clock.isoformat(),
        }
        if action == "dry":
            return dict(record, state="preview", native=previous)
        save(path, record)
    require(record["key"] == key, "wrong operation")
    chosen = record["ids"]
    require(set(chosen) <= {r[1] for r in data}, "ledger differs from approved materials")
    if not chosen:
        return {"state": "already_handled", "excluded": len(record["excluded"])}
    receipt = lookup(lane, key, chosen)
    if not receipt and action == "run" and not record.get("started") and not record.get("native"):
        actor, version = profile(lane)
        require(version == record["version"], "template version changed")
        if resumed:
            require(set(chosen) <= set(verified(d, part, data)), "formal material has changed")
        # Never post when another publisher has since reserved these materials.
        blocked = existing(lane, chosen)
        if blocked:
            chosen = [mid for mid in chosen if mid not in blocked]
            record.update(ids=chosen, excluded=sorted(set(record["excluded"]) | blocked))
            save(path, record)
            if not chosen:
                return {"state": "already_handled", "excluded": len(record["excluded"])}
        record["started"] = now().isoformat()
        save(path, record)
        try:
            submit(lane, actor, version, key, chosen)
        except Exception as exc:
            record["transport_error"] = getattr(exc, "code", type(exc).__name__)
            save(path, record)
        receipt = lookup(lane, key, chosen)
    if not receipt:
        return {"state": "reconcile", "requested": len(chosen), "error": record.get("transport_error")}
    if action == "run" and record.get("native") != receipt:
        record.update(native=receipt)
        save(path, record)
    return dict(
        receipt,
        requested=len(chosen),
        excluded=len(record["excluded"]),
        invalid=len(record["invalid"]),
        **progress(lane, receipt["run"], chosen),
    )


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["status", "dry", "run"])
    parser.add_argument("lane", choices=["x", "fb"])
    parser.add_argument("--day")
    args = parser.parse_args()
    lane = args.lane
    sys.path.insert(0, str(XROOT if lane == "x" else FBROOT))
    dates = [(now().date() - timedelta(days=off)).strftime("%Y%m%d") for off in (1, 0)]
    if args.day:
        require(bool(re.fullmatch(r"20\d{6}", args.day)), "date")
        require(args.action != "run" or args.day in dates, "no historical replay")
        dates = [args.day]
    errors = 0
    if args.action == "run":
        import fcntl

        lock = (ROOT / ("material-" + lane + ".lock")).open("a")
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    for day in dates:
        d = ROOT / "days" / day
        if not (d / "meta.json").is_file():
            continue
        for part in ["A", "D"] if day == "20261215" else ["D"]:
            groups = [("", None)]
            if part == "D" and "board_day" in load(d / "meta.json"):
                try:
                    data = batch(d, part)
                    groups = board_groups(d, lane, data, now())
                    if not groups and args.action != "run":
                        print(json.dumps(dict(day=day, part=part, lane=lane, state="waiting", count=len(data))))
                except Exception as exc:
                    print(json.dumps(dict(day=day, lane=lane, state="error", error=type(exc).__name__)))
                    errors += 1
                    continue
            for suffix, data in groups:
                rec = load(d / f"handoff-{part}-{lane}{suffix}.json")
                if args.action == "run" and rec and (rec.get("native", {}).get("run") or not rec.get("ids")):
                    continue
                try:
                    summary = process(d, part, lane, args.action, data=data, suffix=suffix)
                    if summary["state"] in ("reconcile", "failed", "rejected"):
                        errors += 1
                except Exception as e:
                    summary = {"state": "error", "error": getattr(e, "code", type(e).__name__)}
                    if isinstance(e, ValueError):
                        summary["detail"] = str(e)[:100]
                    errors += 1
                if args.action != "run" or summary.get("state") != "waiting":
                    print(json.dumps(dict(day=day, part=part+suffix, lane=lane, **summary),
                                     ensure_ascii=False), flush=True)
    if errors:
        sys.exit(1)


if __name__ == "__main__":
    main()
