"""Read-only, permission-scoped execution summaries for the template list."""
from datetime import datetime, timedelta
import logging

from ai_video_editing.runtime import owner
from . import daily, recut, recut_rank, recut_schedule
from .processing import batch_dto

LOG = logging.getLogger(__name__)


def execution(batch):
    """Use the same production, intake and publishing receipts as the batch detail."""
    auto = batch.get("automation") or {}
    stage = auto.get("stage", "")
    orders = auto.get("deliveries", [])
    states = {d["state"] for d in orders}
    issues = [
        f"{name} {batch[k]}" for k, name in (
            ("unknown", "入库待核对"), ("intake_failed", "入库失败"), ("failed", "剪辑失败"),
            ("rejected", "复核未通过"), ("shortage", "缺口"), ("closed_before_start", "已关闭"),
        ) if batch.get(k)
    ]
    # One destination can fail while other orders are still being reconciled.
    failed = sum(d["state"] in ("提交被拒", "发布失败", "无成功帖") for d in orders)
    active = sum(d["state"] in ("已提交", "发布处理中") for d in orders)
    partial = sum(d["state"] == "部分发布" for d in orders)
    skipped = sum(d["state"] == "已跳过" for d in orders)
    delivery_issues = failed or skipped or partial
    posts = [d["published"] for d in orders if d.get("published") is not None]
    confirmed = f"已确认 {sum(posts)} 帖" if posts else ""
    if delivery_issues:
        issues.extend(f"{n} 单{label}" for n, label in (
            (failed, "失败"), (active, "处理中"), (partial, "部分发布"), (skipped, "跳过")
        ) if n)
    progress = ""
    if batch.get("total") is not None:
        progress = f"入库 {batch.get('stored', 0)}/{batch['total']}"
        if batch.get("review"):
            progress = f"待审核 {batch['review']} 条"
        elif batch["status"] == "running" and not batch.get("pending_intake"):
            progress = f"已剪 {batch.get('finished', 0)}/{batch['total']}"
    result = dict(at=batch.get("started_at" if batch.get("daily") else "created_at") or "",
                  batch=batch["id"], stage=batch["stage"])

    def report(status, label, reason=""):
        detail = reason or " · ".join(issues) or progress or batch["stage"]
        return dict(result, status=status, label=label, detail=detail,
                    attention=bool(issues or status in ("partial", "failed", "unknown")))

    if batch.get("unavailable"):
        return report("unknown", "记录待核对", batch["stage"])
    if batch.get("unknown") or any(d.get("unknown") for d in orders) or stage == "发布待核对" or states & {"发布待核对","核对中"}:
        return report("unknown", "回执待核对", "入库回执待核对" if batch.get("unknown") else "发布回执待核对")
    if stage in ("停止交接", "交接待重试", "提交被拒", "发布失败", "无成功帖", "已跳过"):
        return report("failed" if stage in ("提交被拒","发布失败","无成功帖") else "partial",
                      stage, auto.get("error"))
    if batch["status"] == "failed":
        return report("failed", "剪辑失败" if batch.get("failed") else "执行失败", batch["stage"])
    if batch["status"] == "running":
        return report("running", "制作中" if not batch.get("pending_intake") else "入库中")
    if batch.get("review"):
        return report("review", "待审核")
    if batch.get("intake_failed") and not batch.get("stored"):
        return report("failed", "入库失败")
    if delivery_issues:
        detail = " · ".join(filter(None, [*issues, confirmed, auto.get("error")]))
        return report("partial", "发布有异常" if failed or skipped else "部分发布", detail)
    if stage in ("部分发布", "部分未入库", "未取得有效入库回执"):
        return report("partial", stage if stage.startswith("部分") else "交接异常", auto.get("error") or stage)
    if issues or batch["status"] == "partial":
        return report("partial", "部分完成", "" if issues else batch["stage"])
    if batch["status"] == "pending":
        problem = "失败" in batch["stage"] or "待核对" in batch["stage"]
        return report("unknown" if problem else "pending", "待核对" if problem else "等待中", batch["stage"])
    if stage in ("发布处理中", "发布已提交", "已提交") or active:
        return report("running", "发布处理中", confirmed)
    if stage == "已发布":
        return report("ready", "已发布", confirmed)
    if stage in ("制作中","制作入库中"):
        return report("running", "入库核对中")
    if batch["status"] == "ready" and batch.get("total"):
        return report("ready", "全部入库")
    return report("unknown", "待核对", batch["stage"])


def annotate(db, actor, templates, now):
    # Scan only batch identifiers. Materialize targets and outputs for the most recent
    # visible batch of each template, never every historical batch on a list refresh.
    newest = {}
    for row in db.execute("""SELECT id,created,json_extract(config,'$.id') AS tid FROM batches
                             WHERE owner=? OR ? ORDER BY created DESC,rowid DESC""",
                          (owner(actor), actor["admin"])):
        newest.setdefault(row["tid"], row)
    for cfg in templates:
        tid = cfg["id"]
        try:
            p = cfg.get("recut", {})
            if cfg["enabled"] and p.get("scheduled", cfg["style"] == recut_rank.STYLE):
                plan = cfg["schedule_today"] = recut_schedule.overview(db, cfg, now.date())
                # Match the scheduler's same-day ten-minute retry window.
                failed = db.execute("""SELECT min(updated) FROM recut_run WHERE template=? AND day=?
                    AND version=? AND stage='选材待重试' AND bid IS NULL""",
                    (tid, now.date().isoformat(), cfg["version"])).fetchone()[0]
                if failed:
                    retry = datetime.fromtimestamp(failed+600, now.tzinfo)
                    at = retry.strftime("%Y-%m-%d %H:%M")
                    if retry.date() == now.date() and (not plan["next_at"] or at < plan["next_at"]):
                        plan.update(next_at=at, retry=True)
                if plan["next_at"] and plan["next_at"] < now.strftime("%Y-%m-%d %H:%M"):
                    plan["due"] = True
            row = newest.get(tid)
            last = recut.latest(db, tid) if p else {}
            if p:
                cfg["latest"] = last
            # No-batch rows are one-shot selection outcomes, so updated is the
            # recorded attempt time. A real batch always uses its creation time.
            if last and not last["batch"] and (not row or last["at"] >= row["created"]):
                cfg["execution"] = dict(at=last["at"], batch="", status="partial", label=last["stage"],
                                        detail=last["error"] or "未生成批次", attention=True)
            elif row:
                batch = db.execute("SELECT * FROM batches WHERE id=?", (row["id"],)).fetchone()
                cfg["execution"] = execution(batch_dto(db, batch, False))
        except (KeyError, TypeError, ValueError, AttributeError, IndexError):
            LOG.exception("Cannot read clip template execution %s", tid)
            cfg["execution"] = dict(status="unknown", label="记录待核对", detail="读取执行记录失败", attention=True)


def independent():
    cfg = dict(daily.template(), can_edit=False)
    now = daily._now()
    if cfg["enabled"]:
        planned = now.replace(hour=8, minute=25, second=0, microsecond=0)
        if planned <= now:
            planned += timedelta(days=1)
        cfg["schedule_today"] = dict(next_at=planned.strftime("%Y-%m-%d %H:%M"), estimated=True)
    latest = daily.latest_batch()
    if latest:
        cfg["latest_id"] = latest["id"]
        cfg["execution"] = execution(latest)
    else:
        cfg.pop("latest_id", None)
    return cfg
