"""Enroll new renders for automatic, source-bound custom-material delivery."""
import json
import logging
import time

from .runtime import owner, packed

LOG = logging.getLogger(__name__)
TABLE = "ai_editor_material_intake"


def setup(rt):
    with rt.db(True) as db:
        db.execute(f"""CREATE TABLE IF NOT EXISTS {TABLE} (
            task_id TEXT PRIMARY KEY, owner TEXT NOT NULL, actor TEXT NOT NULL,
            state TEXT NOT NULL, error TEXT NOT NULL DEFAULT '',
            next_at REAL NOT NULL DEFAULT 0, created REAL NOT NULL)""")
        db.execute(f"CREATE INDEX IF NOT EXISTS ai_editor_material_due ON {TABLE}(state,next_at)")


def enroll(db, tid, actor):
    # Written in the render transaction. Existing/historical renders are never
    # swept into the material library by a restart or a list-page request.
    trusted = {k: actor.get(k) for k in ("tenant_key", "user_id", "email")}
    db.execute(f"INSERT INTO {TABLE}(task_id,owner,actor,state,created) "
               "VALUES(?,?,?,'pending',?) ON CONFLICT(task_id) DO NOTHING",
               (tid, owner(actor), packed(trusted), time.time()))


def tick(flow):
    from .youtube_material import association, frozen_task
    with flow.rt.db() as db:
        row = db.execute(f"SELECT i.* FROM {TABLE} i JOIN tasks t ON t.id=i.task_id "
                         "AND t.owner=i.owner WHERE t.status='completed' "
                         "AND i.state IN ('pending','retry_wait') AND i.next_at<=? "
                         "ORDER BY i.next_at,i.created LIMIT 1", (time.time(),)).fetchone()
    if row is None:
        return False
    actor, tid = json.loads(row["actor"]), row["task_id"]
    state, error, delay = "submitted", "", 0
    try:
        if not flow.saved(actor, tid):
            _, unit = frozen_task(flow.rt, actor, tid)
            known = association(flow.rt, actor, unit)
            if known is None:
                state, error = "needs_binding", "请补选成片所属产品和剧目后入库"
            else:
                flow.finalize(actor, tid, {})
    except Exception as exc:
        # Preparation is read-only; it can retry without repeating a remote POST.
        # Once finalized, the existing delivery ledger owns all writes/readback.
        temporary = getattr(exc, "status", None) not in (400, 403, 404, 409, 422)
        state, delay = ("retry_wait", 60) if temporary else ("needs_binding", 0)
        error = (getattr(exc, "message", None) or "素材入库准备暂未完成，稍后自动重试")[:240]
        LOG.warning("Automatic material preparation failed for %s (%s)", tid, type(exc).__name__)
    with flow.rt.db(True) as db:
        db.execute(f"UPDATE {TABLE} SET state=?,error=?,next_at=? WHERE task_id=?",
                   (state, error, time.time()+delay, tid))
    return True


def decorate(flow, actor, items):
    """Batch-read local state only; listing works never submits material."""
    if not items:
        return items
    ids = [item["id"] for item in items]
    placeholders = ",".join("?" for _ in ids)
    with flow.rt.db() as db:
        intents = {r["task_id"]: r for r in db.execute(
            f"SELECT task_id,state,error FROM {TABLE} WHERE owner=? AND task_id IN ({placeholders})",
            (owner(actor), *ids))}
        receipts = {r["task_id"]: r for r in db.execute(
            f"SELECT task_id,state,error,material_id,snapshot FROM ai_youtube_final_material "
            f"WHERE owner=? AND task_id IN ({placeholders})", (owner(actor), *ids))}
    for item in items:
        saved, intent = receipts.get(item["id"]), intents.get(item["id"])
        status = {"state": "manual", "error": "", "material_id": "", "product": ""}
        if saved:
            drama = json.loads(saved["snapshot"])["drama"]
            status.update(state=saved["state"], error=saved["error"],
                          material_id=saved["material_id"] or "", product=drama["product"])
        elif intent:
            status.update(state=intent["state"], error=intent["error"])
        item["material_upload"] = status
    return items
