"""Durable TT caption notices sent through the existing personal Feishu alert route."""

import re
import time
import uuid
from datetime import timezone, timedelta

from .pub_store import connection, load


SCHEMA = """CREATE TABLE IF NOT EXISTS ttp_copy_notice(
 event TEXT PRIMARY KEY,job_id INTEGER NOT NULL,body TEXT NOT NULL,state TEXT NOT NULL DEFAULT 'pending',
 attempts INTEGER NOT NULL DEFAULT 0,next_try REAL NOT NULL DEFAULT 0,uncertain_since REAL NOT NULL DEFAULT 0,
 lease TEXT NOT NULL DEFAULT '',message_id TEXT NOT NULL DEFAULT '',last_error TEXT NOT NULL DEFAULT '')"""


def record(db, job_id, event, body):
    db.execute(
        "INSERT OR IGNORE INTO ttp_copy_notice(event,job_id,body) VALUES(?,?,?)",
        (event, job_id, body),
    )


def queue(db, slot, reason, *, retry_at=None):
    row = db.execute(
        """SELECT j.id,j.template_name,s.account_id,s.account_json,s.material_id FROM ttp_slot s
           JOIN ttp_job j ON j.id=s.job_id WHERE s.slot_key=?""", (slot,),
    ).fetchone()
    if not row:
        return
    job = row["id"]
    heading = f"TT 自动发布 · {row['template_name']} · 批次 #{job}"
    if retry_at:
        when = retry_at.astimezone(timezone(timedelta(hours=8))).strftime("%m-%d %H:%M:%S")
        text = f"{heading}\nAI 文案遇到限流，受影响频道等待 AI 成稿。已安排北京时间 {when} 起重试。\n{reason}"
        record(db, job, f"tt-promotion:copy:backoff:{job}", text)
    else:
        name = load(row["account_json"]).get("display_name") or row["account_id"]
        line = f"• {name}（#{row['account_id']}），素材 {row['material_id']} · {reason}"
        prefix = f"tt-promotion:copy:failed:{job}:"
        pending = db.execute(
            """SELECT event,body FROM ttp_copy_notice WHERE job_id=? AND event LIKE ?
               AND state='pending' AND attempts=0 LIMIT 1""", (job, prefix + "%"),
        ).fetchone()
        if pending:
            if line not in pending["body"].splitlines():
                db.execute("UPDATE ttp_copy_notice SET body=? WHERE event=?",
                           (pending["body"] + "\n" + line, pending["event"]))
            return
        text = f"{heading}\n以下任务的 AI 文案失败，无法使用 AI 稿发布。\n{line}"
        record(db, job, prefix + str(row["account_id"]), text)


def queue_historical_batch(path, job_id):
    """Explicit catch-up for one requested batch. Publication facts are read-only."""
    key = f"tt-promotion:copy:historical:{job_id}"
    with connection(path, write=True) as db:
        rows = db.execute(
            """SELECT j.template_name,s.account_id,s.account_json,c.reason,t.status FROM ttp_job j
               JOIN tt_auto_template_version v ON v.template_id=j.template_id AND v.version=j.version
               JOIN ttp_slot s ON s.job_id=j.id JOIN ttp_copy c ON c.slot_key=s.slot_key
               LEFT JOIN tt_auto_task t ON t.run_id=s.native_run_id AND t.account_id=s.account_id
               WHERE j.id=? AND json_extract(v.config_json,'$.ai_copy')=1 AND c.state='final'
               AND c.source='template' AND c.reason<>'' ORDER BY s.rowid""", (job_id,),
        ).fetchall()
        if not rows:
            raise ValueError("指定批次没有历史 AI 回退记录")
        statuses = {"published": "已发布", "failed": "发布失败", "no_candidate": "复核无合格素材"}
        lines = [f"TT 自动发布 · {rows[0]['template_name']} · 批次 #{job_id}",
                 f"补发 AI 文案异常提醒，共 {len(rows)} 条采用了模板稿。"]
        for r in rows:
            name = load(r["account_json"]).get("display_name") or r["account_id"]
            status = statuses.get(r["status"], r["status"] or "等待平台任务")
            lines.append(f"• {name}（#{r['account_id']}） · {r['reason']} · {status}")
        record(db, job_id, key, "\n".join(lines))
    return key


def previously_rejected(error):
    # The shared transport raises these before sending, or for an explicit HTTP rejection.
    return isinstance(error, (ImportError, FileNotFoundError)) or isinstance(error, RuntimeError) and (
        str(error).startswith(("missing Feishu appId/appSecret", "feishu token failed:"))
        or re.match(r"HTTP (?:400|401|403|404|429):", str(error)) is not None
    )


def deliver_one(path, *, event=None, sender=None):
    current = time.time()
    with connection(path, write=True) as db:
        row = db.execute(
            """SELECT * FROM ttp_copy_notice WHERE state IN ('pending','sending','retry') AND next_try<=?
               AND (? IS NULL OR event=?) ORDER BY next_try,rowid LIMIT 1""", (current, event, event),
        ).fetchone()
        if not row:
            return False
        uncertain = row["uncertain_since"]
        # Feishu deduplicates the same UUID for one hour. A crash or a timeout after
        # send can still be resolved with that same UUID inside the guaranteed period.
        if uncertain and current - uncertain >= 55 * 60:
            db.execute("UPDATE ttp_copy_notice SET state='unknown',lease='' WHERE event=?", (row["event"],))
            return True
        token = uuid.uuid4().hex
        db.execute(
            """UPDATE ttp_copy_notice SET state='sending',lease=?,next_try=?,attempts=attempts+1,
               uncertain_since=? WHERE event=?""", (token, current + 90, uncertain or current, row["event"]),
        )
    receipt, err = "", ""
    try:
        if sender is None:
            from features.story_copy.alerts import send
            sender = send
        receipt = sender(row["event"], row["body"])
        if not isinstance(receipt, str) or not receipt.startswith("om_"):
            raise RuntimeError("missing_message_id")
    except Exception as exc:
        err = type(exc).__name__
        state = "retry"
        if not uncertain and previously_rejected(exc):
            since = 0
        else:
            since = uncertain or current
        delay = min(300, 20 * 2 ** min(row["attempts"], 4))
        next_try = current + delay
        receipt = ""
    else:
        state, since, next_try = "sent", 0, 0
    with connection(path, write=True) as db:
        db.execute(
            """UPDATE ttp_copy_notice SET state=?,lease='',message_id=?,last_error=?,uncertain_since=?,next_try=?
               WHERE event=? AND lease=?""", (state, receipt, err, since, next_try, row["event"], token),
        )
    return True
