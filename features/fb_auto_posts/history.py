"""Scoped, read-only projections for the FB history screen. No queue transitions."""
from datetime import datetime, timedelta, timezone
import json
import re

from .run_summary import annotate_runs

BJ = timezone(timedelta(hours=8))
REVIEW = "(a.status='unknown' OR a.unknown_outcome=1)"
TASK_TIME = "coalesce(nullif(a.planned_publish_at_utc,''),a.created_at_utc)"
RUN_TIME = "coalesce(nullif(d.created_at_utc,''),r.created_at_utc)"
RUN_FROM = """ FROM fb_auto_run r JOIN fb_auto_template t ON t.id=r.template_id
               LEFT JOIN fb_auto_due_slot d ON r.trigger_type='manual' AND d.trigger_type='manual'
               AND d.template_id=r.template_id AND d.slot_key=r.slot_key"""
RUN_FIELDS = """r.id,r.template_id,r.template_version,t.name,t.status template_status,
         r.status,r.trigger_type,r.created_at_utc,r.completed_at_utc,r.planned_publish_at_utc,
         r.total_pages,r.publishable_pages,r.missing_token_pages,r.schedule_policy,
         d.id manual_plan_id,d.created_at_utc submitted_at_utc,
         json_extract(d.candidate_json,'$.request.candidate_pool.kind') candidate_kind,
         CASE WHEN r.trigger_type='manual' THEN r.config_json END config_json"""
TASK_FROM = """ FROM fb_auto_task a JOIN fb_auto_run r ON r.id=a.run_id AND r.template_id=a.template_id
                JOIN fb_auto_template t ON t.id=r.template_id"""
PLAN_STATES = dict(pending="awaiting_selection", preparing="selecting", cancelled="cancelled",
                   missed="stopped", failed="failed")
FILTERS = {"template_id", "trigger_type", "from", "to"}
VIEWS = {"batches": FILTERS | {"status", "plan_id", "page"},
         "tasks": FILTERS | {"result", "page_id", "task_id", "page"},
         "detail": {"run_id", "page", "result"}, "info": {"task_id", "page"},
         "extras": {"run_id", "page"}, "config": {"run_id"}}
RESULTS = {"review": REVIEW, "unknown": "a.status='unknown'",
           "checking": "a.status<>'unknown' AND a.unknown_outcome=1",
           "failed": "a.status IN ('failed','failed_without_retry')",
           "published": "a.status='published'", "skipped": "a.status='skipped'",
           "submitted": "a.status='submitted'", "ready": "a.status='ready'",
           "running": "a.status IN ('preparing','running')",
           "waiting": "a.status IN ('planned','queued')",
           "cancelled": "a.status IN ('cancelled','canceled')"}


def _checked(query):
    if any(len(values) != 1 for values in query.values()):
        raise ValueError
    q = {k: v[0] for k, v in query.items()}
    view = q["view"]
    if view not in VIEWS or set(q) - {"view"} - VIEWS[view]:
        raise ValueError
    for k in ("page", "template_id", "task_id", "run_id", "page_id", "plan_id"):
        if k in q:
            if not re.fullmatch(r"[1-9][0-9]{0,19}", q[k]):
                raise ValueError
            if k != "page_id":
                q[k] = int(q[k])
                if q[k] > (2**31-1 if k == "page" else 2**63-1):
                    raise ValueError
    if view in {"detail","extras","config"} and not q.get("run_id"):
        raise ValueError
    if view == "info" and not q.get("task_id"):
        raise ValueError
    if "result" in q and q["result"] not in RESULTS:
        raise ValueError
    if "status" in q and not re.fullmatch("[a-z_]{1,32}", q["status"]):
        raise ValueError
    if "trigger_type" in q and q["trigger_type"] not in ("auto","manual"):
        raise ValueError
    for key in ("from","to"):
        if key in q:
            d = datetime.strptime(q[key], "%Y-%m-%d").replace(tzinfo=BJ)
            if key == "to":
                d += timedelta(days=1)
            q[key] = d.astimezone(timezone.utc).replace(tzinfo=None).isoformat()
    if "from" in q and "to" in q and q["from"] >= q["to"]:
        raise ValueError
    return q


def _where(scope, q, timestamp, source):
    clause, args = scope
    conditions = ["1=1" + clause]
    args = list(args)
    for key, expression in [("template_id","t.id="), ("trigger_type",source+".trigger_type="),
                            ("from",timestamp+">="), ("to",timestamp+"<"),
                            ("plan_id","d.id="), ("page_id","a.page_id="), ("task_id","a.id="),
                            ("run_id","r.id=")]:
        if key in q:
            conditions.append(expression+"?")
            args.append(q[key])
    if "result" in q:
        conditions.append(RESULTS[q["result"]])
    return " WHERE " + " AND ".join(conditions), args


def _pager(q, total, size=50):
    pages = max(1, (total+size-1)//size)
    page = min(q.get("page",1), pages)
    return dict(page=page, pages=pages, total=total, limit=size), (page-1)*size


def _runs(conn, query, args, now):
    rows = [dict(row) for row in conn.execute("SELECT "+RUN_FIELDS+RUN_FROM+query, args)]
    annotate_runs(conn, rows, now)
    for row in rows:
        row.pop("config_json", None)
    return rows


def _batches(conn, scope, q, now):
    rows = _runs(conn, *_where(scope, q, RUN_TIME, "r"), now)
    where, args = _where(scope, q, "d.created_at_utc", "d")
    sql = """SELECT d.id manual_plan_id,d.template_id,d.template_version,t.name,d.trigger_type,d.status,
             d.error_code,d.error_message,d.created_at_utc,d.updated_at_utc,d.available_at_utc,
             json_extract(d.candidate_json,'$.request.candidate_pool.kind') candidate_kind
             FROM fb_auto_due_slot d JOIN fb_auto_template t ON t.id=d.template_id""" + where + """
             AND d.trigger_type='manual' AND d.run_id IS NULL
             AND NOT EXISTS (SELECT 1 FROM fb_auto_run r
                              WHERE r.template_id=d.template_id AND r.slot_key=d.slot_key)"""
    for plan in conn.execute(sql, args):
        rows.append(dict(plan, isPlan=True, display_status=PLAN_STATES.get(plan["status"],"attention_required")))
    if "status" in q:
        rows = [row for row in rows if row["display_status"] == q["status"]]
    rows.sort(key=lambda row: (row.get("submitted_at_utc") or row["created_at_utc"],
                                row.get("id") or row["manual_plan_id"], bool(row.get("isPlan"))), reverse=True)
    stats = dict(active=0, completed=0, attention=0)
    upcoming = False
    for row in rows:
        status = row["display_status"]
        stats["active"] += int(status in {"running","selecting"})
        stats["completed"] += int(status == "completed")
        stats["attention"] += int(status in {"attention_required","partial_failed","failed"})
        upcoming |= status in {"awaiting_selection","selecting"}
    result, offset = _pager(q, len(rows), 20)
    return dict(result, items=rows[offset:offset+20], stats=stats, polling=upcoming)


def _tasks(conn, scope, q, now):
    where, args = _where(scope, q, TASK_TIME, "r")
    source = TASK_FROM + where
    stats = dict(conn.execute("""SELECT count(*) total,
                 count(CASE WHEN a.status IN ('preparing','running') THEN 1 END) active,
                 count(CASE WHEN a.status='published' THEN 1 END) completed,
                 count(CASE WHEN """ + REVIEW + " THEN 1 END) attention" + source, args).fetchone())
    result, offset = _pager(q, stats["total"])
    order = "a.id" if "run_id" in q else TASK_TIME + " DESC,a.id DESC"
    sql = """SELECT a.id,a.run_id,a.template_id,t.name,r.template_version,a.page_id,a.status,
             a.unknown_outcome,a.material_id,a.content_id,a.planned_publish_at_utc,a.created_at_utc,
             a.completed_at_utc,a.graph_post_id graph_object_id,a.error_code,a.skip_reason,
             a.prepared_at_utc,a.prepared_profile,a.schedule_policy
             """ + source + " ORDER BY " + order + " LIMIT 50 OFFSET ?"
    items = [dict(row) for row in conn.execute(sql, [*args,offset])]
    for item in items:
        if item["schedule_policy"] == "target_midnight_v1":
            due = str(item["planned_publish_at_utc"]) <= now.astimezone(timezone.utc).isoformat()
            if item["status"] in ("planned","preparing"):
                item["schedule_state"] = "late_preparing" if due else "preparing"
            if item["status"] == "ready":
                item["schedule_state"] = "ready_to_publish" if due else "waiting_publish"
    return dict(result, items=items, stats=stats)


def _object(raw):
    try:
        parsed = json.loads(raw)
    except (ValueError, TypeError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _info(conn, scope, q):
    where, args = _where(scope, q, TASK_TIME, "r")
    task = conn.execute("SELECT a.id,a.selection_json,a.error_message"+TASK_FROM+where, args).fetchone()
    if task is None:
        return None
    selection = _object(task["selection_json"])
    story = selection.get("story_copy")
    story = story if isinstance(story, dict) else {}
    total = conn.execute("SELECT count(*) FROM fb_auto_publish_attempt WHERE task_id=?", (task["id"],)).fetchone()[0]
    result, offset = _pager(q,total)
    attempts = conn.execute("""SELECT sequence,result_kind,error_code,created_at_utc
                  FROM fb_auto_publish_attempt WHERE task_id=? ORDER BY sequence LIMIT 50 OFFSET ?""",
                            (task["id"],offset))
    return dict(result, title=str(story.get("title") or "")[:1000],
                message=str(story.get("description") or story.get("message") or story.get("body") or "")[:20000],
                reason=str(selection.get("reason") or "")[:3000], error=str(task["error_message"] or "")[:3000],
                items=[dict(item) for item in attempts])


def _extras(conn, q):
    sql = """SELECT w.page_id,'waiting' kind,p.skip_reason reason,w.next_check
             FROM fb_auto_mobo_wait w JOIN fb_auto_run_page p ON p.run_id=w.run_id AND p.page_id=w.page_id
             WHERE w.run_id=?
             UNION ALL SELECT a.page_id,'skipped',coalesce(nullif(a.skip_reason,''),a.error_code),NULL
             FROM fb_auto_task a WHERE a.run_id=? AND a.status='skipped'
             UNION ALL SELECT p.page_id,'skipped',p.skip_reason,NULL
             FROM fb_auto_run_page p WHERE p.run_id=? AND p.snapshot_status='skipped'
             AND NOT EXISTS (SELECT 1 FROM fb_auto_task a WHERE a.run_id=p.run_id AND a.page_id=p.page_id)"""
    params = (q["run_id"],)*3
    total = conn.execute("SELECT count(*) FROM ("+sql+")", params).fetchone()[0]
    result, offset = _pager(q,total)
    rows = conn.execute(sql + " ORDER BY 4 DESC,1,3 LIMIT 50 OFFSET ?", (*params,offset))
    return dict(result, items=[dict(row) for row in rows])


def history_page(store, actor, query, error):
    try:
        q = _checked(query)
    except (KeyError, TypeError, ValueError, OverflowError):
        raise error("invalid_request", "请检查日期、筛选项和编号", 400) from None
    scope = store._scope_clause(actor, "t")
    now, view = store.now_fn(), q["view"]
    with store.connect() as conn:
        conn.execute("PRAGMA query_only=ON")
        conn.execute("BEGIN")
        if view == "batches":
            data = _batches(conn, scope, q, now)
        elif view == "tasks":
            data = _tasks(conn, scope, q, now)
        elif view == "info":
            data = _info(conn, scope, q)
        else:
            where, args = _where(scope, {"run_id":q["run_id"]}, RUN_TIME, "r")
            if view == "detail":
                runs = _runs(conn, where, args, now)
                data = dict(_tasks(conn, scope, q, now), run=runs[0]) if runs else None
            else:
                run = conn.execute("SELECT r.config_json"+RUN_FROM+where, args).fetchone()
                data = None if run is None else (
                    dict(config=_object(run[0])) if view == "config" else _extras(conn,q))
        if data is None:
            raise error("fb_auto_run_not_found", "记录不存在或不可见", 404)
        if view in ("batches","tasks"):
            sql = "SELECT t.id,t.name FROM fb_auto_template t WHERE 1=1"+scope[0]+" ORDER BY t.id DESC"
            data["templates"] = [dict(item) for item in conn.execute(sql, scope[1])]
        return dict(data, ok=True)
