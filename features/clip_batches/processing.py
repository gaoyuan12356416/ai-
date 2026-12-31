"""One batch coordinator per store. Existing editor workers still own all render leases."""

import json
import logging
import os
import threading
import time
from collections import Counter

from ai_video_editing import catalog_imports, output_storage, source_jobs, youtube_material as delivery
from ai_video_editing.runtime import check, owner, packed
from . import romance_daily
from ai_video_editing.youtube_material_io import MaterialIO, resolve_drama
from .engine import Engine, _outputs

LOG = logging.getLogger(__name__)


def editor_actor(actor):
    return dict(actor, tenant_key="clip-batches:" + str(actor["tenant_key"]), user_id=str(actor["user_id"]))


class BatchOrder:
    """Carry the oldest requesting batch's position into derived episode work."""
    def __init__(self, store, rt):
        self.store, self.rt = store, rt
        self.lock = threading.Lock()
        self.until = 0

    def __call__(self):
        # Take both read snapshots before acquiring an editor writer lock.
        with self.lock:
            if time.monotonic() < self.until:
                return self.ranks
            episodes, assets, series = {}, {}, set()
            with self.store.db() as db:
                rows = db.execute("""SELECT b.actor,t.target,b.id FROM batches b
                    JOIN targets t ON t.batch=b.id WHERE t.done=0
                    ORDER BY b.created,b.rowid,t.rowid""")
                batches = {}
                for row in rows:
                    rank = batches.setdefault(row["id"], len(batches))
                    t = json.loads(row["target"])
                    if not t["count"]:
                        continue
                    who = owner(editor_actor(json.loads(row["actor"])))
                    key = (who, t["catalog"], t["key"])
                    series.add(key)
                    for number in t["episodes"]:
                        episodes.setdefault((*key, number), rank)
            with self.rt.db() as db:
                for key in series:
                    for ep, asset in db.execute("""SELECT episode,asset_id FROM catalog_imports
                            WHERE owner=? AND product=? AND source_key=? AND asset_id!=''""", key):
                        rank = episodes.get((*key, ep))
                        if rank is not None:
                            ident = (key[0], asset)
                            assets[ident] = min(rank, assets.get(ident, rank))
            self.ranks = episodes, assets
            self.until = time.monotonic() + 1
            return self.ranks


def output_dto(row):
    result = json.loads(row["output"])
    state = row["intake"]
    if state == "sent":
        state = {"ready": "stored", "failed": "failed", "unknown": "unknown"}.get(row["state"], "pending")
    return dict(
        result,
        id=row["id"],
        intake=state,
        material_id=row["material_id"] or "",
        intake_error=row["error"] or row["intake_error"],
    )


def _stage_summary(active):
    # Fractions such as 0/1 and 2/6 are local to a single target, not the batch.
    def label(stage):
        if stage.startswith("渲染中"):
            return "渲染队列"
        for name in ("导入剧集", "AI 剧情分析", "AI 选段"):
            if stage.startswith(name):
                return name
        return stage

    stages = Counter(label(stage) for stage in active)
    return " · ".join(f"{name} {n} 项" for name, n in stages.items())


def batch_dto(db, batch, detail=True):
    config = json.loads(batch["config"])
    actor = json.loads(batch["actor"])
    bid = batch["id"]
    targets = []
    all_outputs = {}
    for out in db.execute(
        """SELECT o.*,m.state,m.material_id,m.error FROM outputs o
            JOIN targets t ON t.id=o.target LEFT JOIN ai_youtube_final_material m ON m.task_id=o.id
            WHERE t.batch=? ORDER BY o.rowid""",
        (bid,),
    ):
        all_outputs.setdefault(out["target"], []).append(output_dto(out))
    counts = dict(
        total=0,
        closed_before_start=0,
        finished=0,
        failed=0,
        shortage=0,
        scripts=0,
        stored=0,
        review=0,
        pending_intake=0,
        unknown=0,
        intake_failed=0,
        rejected=0,
    )
    active = []
    for row in db.execute("SELECT * FROM targets WHERE batch=? ORDER BY rowid", (bid,)):
        t = json.loads(row["target"])
        outputs = all_outputs.get(row["id"], [])
        if row["done"] and not t["count"] and not outputs:
            closed = json.loads(row["state"]).get("closed_before_start")
            if closed:
                counts["closed_before_start"] += closed["original_count"]
                continue
        ready = [o for o in outputs if o["status"] == "ready"]
        failed = sum(o["status"] == "failed" for o in outputs)
        counts["total"] += t["count"]
        counts["finished"] += len(ready)
        counts["scripts"] += len({o["script"] for o in ready})
        missing = t["count"] - len(outputs) if row["done"] else 0
        counts["failed"] += failed
        if row["done"] and row["failures"]:
            counts["failed"] += missing
        else:
            counts["shortage"] += missing
        for o in ready:
            counts[
                {"pending": "pending_intake", "failed": "intake_failed"}.get(o["intake"], o["intake"])
            ] += 1
        if not row["done"]:
            active.append(row["stage"])
        elif any(o["status"] == "running" for o in outputs):
            active.append("渲染队列")
        if detail:
            info = {k: t[k] for k in ("id", "content_id", "input_id", "title", "language", "count")}
            if t.get("ranks"):
                info["ranks"] = t["ranks"]
            state = json.loads(row["state"])
            targets.append(
                dict(
                    info,
                    finished=len(ready),
                    progress=row["progress"],
                    stage=row["stage"],
                    error=row["error"],
                    outputs=outputs,
                    episodes=t["episodes"],
                    can_retry=not romance_daily.active(config) and bool(
                        row["done"] and (failed or row["failures"] or (missing and state.get("skipped")))
                    ),
                )
            )
    if active:
        status = "running"
        stage = _stage_summary(active)
    elif counts["pending_intake"]:
        status, stage = "running", "核对入库进度"
    elif counts["rejected"]:
        status, stage = "partial", "自动复核未通过，已跳过不合格成片"
    elif counts["review"]:
        status, stage = "review", "待人工审核"
    elif counts["stored"] == counts["total"]:
        status, stage = "ready", "全部入库"
    elif counts["unknown"]:
        status, stage = "partial", "入库回执待核对"
    elif counts["finished"]:
        status, stage = "partial", "部分完成"
    else:
        status, stage = "failed", "未能出片"
    if counts["closed_before_start"]:
        note = f"已关闭 {counts['closed_before_start']} 条未开始任务"
        if counts["total"]:
            stage += " · " + note
        else:
            status, stage = "partial", note
    automation = {}
    if 'recut' in config:
        from . import recut
        run = db.execute('SELECT stage,error,info FROM recut_run WHERE bid=?',(bid,)).fetchone()
        if run:
            automation = dict(stage=run['stage'], error=run['error'], deliveries=recut.deliveries(db,bid))
            selection = json.loads(run['info'])
            recut.summarize_delivery(automation, selection, automation['deliveries'])
            if detail:
                automation['selection'] = selection
                automation['selection'].pop('superseded_run', None)
                automation['selection'].pop('reserves', None)
    return dict(
        automation=automation,
        id=bid,
        name=config["name"],
        template=config,
        owner=actor["name"],
        created_at=batch["created"],
        status=status,
        stage=stage,
        daily=False,
        targets=targets,
        **counts
    )


class Coordinator:
    def __init__(self, store, rt, io=None):
        self.store, self.rt = store, rt
        rt.batch_order = BatchOrder(store, rt)
        self.engine = Engine(rt)
        # Separate receipt DB. The old editor consumer must never claim ads
        # requests or apply the default social product to an approved output.
        store.root = rt.root
        self.workflow = delivery.Workflow(
            store, store.sources.cat, io or MaterialIO(store.sources.cat.platform)
        )
        self.stop = threading.Event()
        self.busy = set()
        self.lock = threading.Lock()

    def step(self, light=False):
        with self.lock, self.store.db() as db:
            row = next(
                (
                    r
                    for r in db.execute(
                        """SELECT t.*,b.actor,b.config FROM targets t
              JOIN batches b ON t.batch=b.id WHERE done=0 AND next_at<=?
              AND (?=0 OR (t.stage NOT LIKE 'AI 选段%' AND t.stage!='排队中'))
              ORDER BY b.created,b.rowid,
                       CASE WHEN t.stage='等待剧集导入队列' AND t.progress=0 THEN 1 ELSE 0 END,
                       next_at,t.rowid""",
                        (time.time(), light),
                    )
                    if r["id"] not in self.busy
                ),
                None,
            )
            if not row:
                return False
            self.busy.add(row["id"])
        try:
            self.advance(row)
        except Exception as exc:
            LOG.warning("Batch %s step %s", row["id"], type(exc).__name__, exc_info=True)
            self.fail(row, exc)
        finally:
            with self.lock:
                self.busy.discard(row["id"])
        return True

    def fail(self, row, exc):
        transient = getattr(exc, "status", None) in (429, 502, 503, 504)
        attempts = row["failures"] + 1
        retry = transient and attempts < 3
        message = getattr(exc, "message", None) or "剪辑步骤异常，可重试该剧"
        with self.store.db(True) as db:
            db.execute(
                "UPDATE targets SET failures=?,next_at=?,error=?,done=?,stage=? WHERE id=? AND done=0",
                (
                    attempts,
                    time.time() + 15 * attempts,
                    str(message)[:240],
                    not retry,
                    "稍后自动重试" if retry else "处理失败",
                    row["id"],
                ),
            )

    def advance(self, row):
        target, config, state, actor = [json.loads(row[k]) for k in ("target", "config", "state", "actor")]
        parent = config.get("edit_mode") == "parent_v1"
        if not target.get("verified"):
            if target["catalog"] == "netshort":
                from .netshort import authorize
                actor = authorize(self.store.sources, actor)
            if parent:
                from . import parent_video
                ref = parent_video.get_source(self.rt, self.store.sources, actor, editor_actor(actor), target)
                target.update(parent=ref, episodes=[], verified=True)
            else:
                numbers = self.store.sources.verify_range(config, target)
                target.update(episodes=numbers, verified=True)
            with self.store.db(True) as db:
                db.execute(
                    "UPDATE targets SET target=?,stage='准备剧集' WHERE id=?", (packed(target), row["id"])
                )
        if not parent and config.get("style") == "dw_recut" and not state:
            with self.store.db() as db:
                rows = db.execute("""SELECT t.state FROM targets t JOIN batches b ON b.id=t.batch
                    WHERE b.owner=(SELECT owner FROM batches WHERE id=?) AND t.id<>?
                    AND json_extract(t.target,'$.catalog')=?
                    AND json_extract(t.target,'$.content_id')=? AND json_extract(t.target,'$.language')=?
                    AND json_extract(b.config,'$.style') IN ('dw_highlight','dw_recut')
                    ORDER BY t.rowid DESC LIMIT 40""",
                    (row["batch"],row["id"],target["catalog"],target["content_id"],target["language"])).fetchall()
            target["history"] = [dict(opening_hash=v["opening_hash"], body_frames=v["body_frames"])
                                 for r in rows for v in json.loads(r[0]).get("items",[])
                                 if v.get("opening_hash") and v.get("body_frames")]
        result = self.engine.step(editor_actor(actor), config, target, state, retry=bool(row["retry"]))
        with self.store.db(True) as db:
            changed = db.execute(
                """UPDATE targets SET state=?,stage=?,progress=?,error=?,done=?,retry=0,
                          next_at=?,failures=0 WHERE id=? AND done=0""",
                (
                    packed(result["state"]),
                    result["stage"],
                    result["progress"],
                    result["error"],
                    result["done"],
                    time.time() + 4,
                    row["id"],
                ),
            )
            if not changed.rowcount:
                return
            for val in result["outputs"]:
                intake = (
                    ("review" if config["intake"] == "review" else "pending")
                    if val["status"] == "ready"
                    else ""
                )
                db.execute(
                    """INSERT INTO outputs(id,target,output,intake) VALUES(?,?,?,?)
                             ON CONFLICT(id) DO UPDATE SET output=excluded.output,
                             intake=CASE WHEN outputs.intake='' THEN excluded.intake ELSE outputs.intake END
                             WHERE outputs.target=excluded.target AND outputs.intake=''""",
                    (val["task_id"], row["id"], packed(val), intake),
                )

    def reconcile_renders(self):
        """A slow or failed later analysis must not hide earlier completed GPU jobs."""
        with self.store.db() as db:
            rows = db.execute("""
                SELECT o.id,o.output,b.config,b.actor FROM outputs o
                JOIN targets t ON o.target=t.id JOIN batches b ON b.id=t.batch
                WHERE o.intake=''
            """).fetchall()
        grouped = {}
        for row in rows:
            item = json.loads(row["output"])
            if item["status"] == "running":
                grouped.setdefault((row["actor"], row["config"]), []).append(item)
        for (who, template), outputs in grouped.items():
            actor = editor_actor(json.loads(who))
            ready = "review" if json.loads(template)["intake"] == "review" else "pending"
            for previous, item in zip(outputs, _outputs(self.rt, actor, outputs, False)):
                if item["status"] == "running":
                    continue
                with self.store.db(True) as db:
                    db.execute(
                        """UPDATE outputs SET output=?,intake=? WHERE id=? AND intake=''
                                  AND output=?""",
                        (
                            packed(item),
                            ready if item["status"] == "ready" else "",
                            item["task_id"],
                            packed(previous),
                        ),
                    )
        self.stop.wait(4)
        return True

    def review_romance(self):
        return self.prepare(romance=True)

    def prepare(self, *, romance=False):
        with self.store.db() as db:
            row = db.execute(
                """SELECT o.id,o.failures,b.actor,b.config,t.target FROM outputs o
                         JOIN targets t ON o.target=t.id JOIN batches b ON b.id=t.batch
                         WHERE o.intake='pending' AND o.next_at<=?
                           AND (COALESCE(json_extract(b.config,'$.recut.source'),'')='romance_catalog')=?
                         ORDER BY o.next_at,o.rowid LIMIT 1""",
                (time.time(),int(romance)),
            ).fetchone()
        if not row:
            return False
        tid = row["id"]
        try:
            self.enroll(tid, *[json.loads(row[k]) for k in ("actor", "config", "target")])
        except Exception as exc:
            LOG.warning("Batch intake preparation %s %s", tid, type(exc).__name__)
            failures = row["failures"] + 1
            retry = failures < 3 and getattr(exc, "status", None) not in (400, 401, 403, 404, 409, 422)
            message = getattr(exc, "message", None) or "素材入库准备暂未完成"
            with self.store.db(True) as db:
                db.execute(
                    "UPDATE outputs SET intake=?,intake_error=?,next_at=?,failures=? WHERE id=? AND intake='pending'",
                    (
                        "rejected" if romance and getattr(exc,"code","") == "romance_rejected"
                        else ("pending" if retry else "failed"),
                        str(message)[:240],
                        time.time() + 15 * failures,
                        failures,
                        tid,
                    ),
                )
        return True

    def enroll(self, tid, actor, config, target):
        private = editor_actor(actor)
        item, unit = delivery.frozen_task(self.rt, private, tid)
        if config.get("edit_mode") == "parent_v1":
            from . import parent_video
            known = parent_video.association(self.rt, self.store.sources, actor, private, target, unit)
            check(item["duration_ms"] <= 1000 * min(config["max_seconds"], target["channel_max_seconds"]),
                  "duration", "成片时长超过本批上限", 409)
        else:
            known = delivery.association(self.rt, private, unit)
        check(
            known and (known["product"], known["source_key"]) == (target["catalog"], target["key"]),
            "source_mismatch",
            "成片源剧与提交时不一致，请核对",
            409,
        )
        sources = self.store.sources
        if target["catalog"] == "netshort":
            from .netshort import authorize
            check(config["product_id"] == 3731, "product", "麦芽入库产品不符", 409)
            actor = authorize(sources, actor)
        product = sources.product(actor, config["product_id"])
        check(product["name"] == config["product_name"], "changed", "目标产品名称已变化，请核对", 409)
        drama = resolve_drama(sources.cat, target["catalog"], target["key"])
        drama.update(product_id=product["id"], target_name=product["name"])
        evidence = []
        if romance_daily.active(config):
            from .romance_review import inspect_task
            evidence = [inspect_task(self.store, self.rt, tid, item, config)]
        request = self.workflow.io.request(item, drama, actor)
        if product["id"] not in (3214, 3642, 3731):
            request["category"] = "fine cut"
        snapshot = dict(
            request=request,
            drama=drama,
            size=output_storage.file_size(self.rt, tid),
            evidence=evidence,
            **{k: item[k] for k in ("width", "height", "duration_ms")}
        )
        cos = output_storage.record(self.rt, tid).get("_cos")
        if cos:
            snapshot["cos_source"] = cos
        with self.store.db(True) as db:
            db.execute(
                """INSERT INTO ai_youtube_final_material(task_id,owner,version,sha256,snapshot,state,created)
                          VALUES(?,?,?,?,?,'queued',?)""",
                (tid, owner(private), item["version"], item["sha256"], packed(snapshot), time.time()),
            )
            db.execute("UPDATE outputs SET intake='sent',intake_error='' WHERE id=?", (tid,))

    def poll(self):
        return self.step(light=True)

    def run(self, job):
        while not self.stop.is_set():
            try:
                if not job():
                    self.stop.wait(1.5)
            except Exception as exc:
                LOG.error("Coordinator %s: %s", job.__name__, type(exc).__name__)
                self.stop.wait(5)

    def analyze(self):
        return source_jobs.execute_one(self.rt, batches=True)

    def download(self):
        job = catalog_imports.claim(self.rt, batches=True)
        if not job:
            return False
        catalog_imports.process(self.rt, self.store.sources.cat, job)
        return True

    def start(self):
        self.threads = [
            threading.Thread(target=self.run, args=(job,), name=job.__name__)
            for job in (
                *([self.step] * max(2, min(8, int(os.getenv("CLIP_TARGET_WORKERS", "2"))))),
                *([self.download] * max(0, min(16, int(os.getenv("CLIP_DOWNLOAD_WORKERS", "0"))))),
                *([self.analyze] * max(0, min(24, int(os.getenv("CLIP_SOURCE_WORKERS", "0"))))),
                self.poll,
                self.reconcile_renders,
                self.prepare,
                self.review_romance,
                self.workflow.tick,
            )
        ]
        from . import recut
        self.threads.append(threading.Thread(target=recut.run, args=(self.store, self.stop), name="dw_daily"))
        for t in self.threads:
            t.start()
