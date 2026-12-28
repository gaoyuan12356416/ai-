"""Private Feishu notices for ready manual outputs. No rendering or approval side effects."""

import hashlib
import json
import logging
import os
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import quote

from ai_video_editing.runtime import owner

LOG = logging.getLogger(__name__)
LINK = "https://ai.yingliangads.com/clip-batches.html#task/"
GROUP_SECONDS = 300

SCHEMA = """
CREATE TABLE IF NOT EXISTS review_notice(
    output_id TEXT PRIMARY KEY REFERENCES outputs(id),
    state TEXT NOT NULL DEFAULT 'pending',
    seen REAL NOT NULL,
    next_at REAL NOT NULL DEFAULT 0,
    attempts INTEGER NOT NULL DEFAULT 0,
    operation TEXT NOT NULL DEFAULT '',
    message_id TEXT NOT NULL DEFAULT '',
    error TEXT NOT NULL DEFAULT '',
    changed REAL NOT NULL
);
"""

# Both the coordinator and the render reconciler can move an output to review.
# Read the committed state, including after a restart or a partial batch failure.
READY = """
FROM outputs o JOIN targets t ON t.id=o.target JOIN batches b ON b.id=t.batch
WHERE o.intake='review' AND json_extract(o.output,'$.status')='ready'
  AND json_extract(b.config,'$.intake')='review'
"""


class Ledger:
    """Open the live batch database only if it exists. Own just the notice table."""

    def __init__(self, path):
        self.path = Path(path)
        with self.db() as db:
            db.execute(SCHEMA)

    @contextmanager
    def db(self):
        db = sqlite3.connect(self.path.resolve().as_uri() + "?mode=rw", uri=True, timeout=5)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("BEGIN IMMEDIATE")
            yield db
            db.commit()
        finally:
            db.close()


def collect(db, now):
    db.execute(
        "INSERT OR IGNORE INTO review_notice(output_id,seen,changed) SELECT o.id,?,? " + READY,
        (now, now),
    )
    db.execute(
        """UPDATE review_notice SET state='withdrawn',changed=? WHERE state='pending' AND
           NOT EXISTS (SELECT 1 FROM outputs WHERE id=review_notice.output_id AND intake='review')""",
        (now,),
    )


def claim(store, now):
    with store.db() as db:
        collect(db, now)
        # Send on completion. If one target stalls, let the others be reviewed.
        batch = db.execute(
            """SELECT b.*, min(n.seen) oldest FROM review_notice n
               JOIN outputs o ON o.id=n.output_id JOIN targets t ON t.id=o.target
               JOIN batches b ON b.id=t.batch
               WHERE n.state='pending' AND o.intake='review' AND n.next_at<=?
               GROUP BY b.id HAVING oldest<=? OR (
                 NOT EXISTS (SELECT 1 FROM targets u WHERE u.batch=b.id AND u.done=0)
                 AND NOT EXISTS (SELECT 1 FROM targets u JOIN outputs v ON v.target=u.id
                   WHERE u.batch=b.id AND v.intake='' AND json_extract(v.output,'$.status')='running'))
               ORDER BY oldest,b.id LIMIT 1""",
            (now, now - GROUP_SECONDS),
        ).fetchone()
        if not batch:
            return
        bid = batch["id"]
        rows = db.execute(
            """SELECT o.id,n.attempts FROM review_notice n
               JOIN outputs o ON o.id=n.output_id JOIN targets t ON t.id=o.target
               WHERE t.batch=? AND n.state='pending' AND o.intake='review' AND n.next_at<=?
               ORDER BY o.id""", (bid, now),
        ).fetchall()
        ids = [r["id"] for r in rows]
        op = "clip-" + hashlib.sha256(json.dumps([bid, ids]).encode()).hexdigest()[:40]
        try:
            actor = json.loads(batch["actor"])
            if not actor.get("tenant_key") or owner(actor) != batch["owner"]:
                raise ValueError("owner")
            user = actor["user_id"]
            name = " ".join(json.loads(batch["config"])["name"].split())
        except Exception:
            db.executemany(
                "UPDATE review_notice SET state='failed',error='owner_or_config',changed=? WHERE output_id=?",
                [(now, i) for i in ids],
            )
            LOG.error("Invalid review recipient or config for %s", bid)
            return
        # This state is durable before any network I/O. A crash must never
        # turn an unconfirmed external write into an automatic resend.
        db.executemany(
            """UPDATE review_notice SET state='unknown',operation=?,attempts=attempts+1,
               error='awaiting_receipt',changed=? WHERE output_id=?""",
            [(op, now, i) for i in ids],
        )
        text = (
            f"AI 剪辑审核提醒｜{name}\n"
            f"你于 {batch['created']} 提交的任务有 {len(ids)} 条新成片待审核。\n"
            "请预览成片，勾选符合要求的素材，点击「确认入库」。\n"
            + LINK + quote(bid, safe="")
        )
        return user, text, op, max(r["attempts"] for r in rows) + 1


def notify(store, send, clock=time.time):
    notice = claim(store, clock())
    if not notice:
        return False
    user, text, op, attempts = notice
    status, message, error, due = "unknown", "", "missing_receipt", 0
    try:
        receipt = send("user_id", user, text, op)
        message = str((receipt or {}).get("message_id") or "").strip()
        if message:
            status, error = "sent", ""
    except Exception as exc:
        error = type(exc).__name__
        if getattr(exc, "uncertain", True) is False:
            if getattr(exc, "retryable", False):
                status = "pending"
                due = clock() + min(3600, 30 * (2 ** min(7, attempts - 1)))
            else:
                status = "failed"
    LOG.log(logging.INFO if message else logging.WARNING,
            "Review notice %s %s receipt=%s error=%s", op, status, message, error)
    with store.db() as db:
        db.execute(
            """UPDATE review_notice SET state=?,message_id=?,error=?,next_at=?,changed=?
               WHERE operation=? AND state='unknown'""", (status, message, error, due, clock(), op),
        )
    return True


def main():
    import app as platform

    logging.basicConfig(level=logging.INFO)
    root = Path(os.getenv("CLIP_BATCH_ROOT", "/mnt/data-disk/clip-batches/state"))
    store = Ledger(root / "batches.sqlite3")
    LOG.info("Review notifier ready")
    while True:
        try:
            if notify(store, platform.send_material_status_feishu_text):
                continue
        except Exception as exc:
            LOG.warning("Review notice polling error %s", type(exc).__name__)
        time.sleep(15)


if __name__ == "__main__":
    main()
