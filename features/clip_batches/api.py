"""HTTP-independent endpoints. The caller provides the verified Feishu actor."""

from datetime import datetime
from ai_video_editing.runtime import Fault, check, owner
from . import daily, recut, recut_publish, recut_rank, recut_schedule, automation
from .processing import batch_dto
from .sources import LANGUAGE_NAMES
from .store import access, TZ


def api(store, actor, verb, path, body):
    admin = actor["admin"]
    if verb == "GET":
        if path.startswith("/product-targets/"):
            parts=path.split("/")
            check(len(parts)==4 and parts[2].isdigit(), "product","请选择素材产品")
            product=int(parts[2])
            check(product in automation.PRODUCTS and parts[3] in automation.lanes(product),
                  "product","当前产品不支持此平台")
            store.sources.product(actor,product)
            return dict(items=recut_publish.templates(store.sources.cat.platform,owner(actor),parts[3],
                                                       **recut_publish.product_options(product)))
        if path.startswith("/mobo-publish-targets/"):
            return dict(items=recut_publish.templates(store.sources.cat.platform, owner(actor),
                                                      path[len("/mobo-publish-targets/"):], mobo=True))
        if path.startswith("/publish-targets/"):
            return dict(items=recut_publish.templates(store.sources.cat.platform, owner(actor), path[len("/publish-targets/"):]))
        if path == "/options":
            return dict(
                products=store.sources.products(actor),
                admin=admin, recut_defaults=recut_rank.DEFAULT, recut_limits=recut_rank.LIMITS,
                languages=[dict(id=k, name=v) for k, v in LANGUAGE_NAMES.items()],
            )
        if path == "/templates":
            values = store.templates(actor)
            with store.db() as db:
                for t in values:
                    if 'recut' in t:
                        if t['enabled'] and t['recut'].get('scheduled',t['style']==recut_rank.STYLE):
                            t['schedule_today']=recut_schedule.overview(db,t,datetime.now(TZ).date())
                        t.update(latest=recut.latest(db, t['id']), can_edit=owner(actor)==db.execute(
                            'SELECT owner FROM templates WHERE id=?',(t['id'],)).fetchone()[0])
            if admin:
                with store.db() as db:
                    attached = db.execute("SELECT 1 FROM schedules WHERE id='daily-mobo'").fetchone()
                if attached:
                    values.insert(0, dict(daily.template(), can_edit=False))
            return dict(items=values)
        if path == "/batches":
            with store.db() as db:
                values = [
                    batch_dto(db, row, False)
                    for row in db.execute(
                        "SELECT * FROM batches WHERE (owner=? OR ?) ORDER BY rowid DESC",
                        (owner(actor), admin),
                    )
                ]
            if admin:
                values.extend(daily.batches())
            return dict(items=sorted(values, key=lambda v: v["created_at"], reverse=True))
        if path.startswith("/batches/"):
            bid = path[len("/batches/") :]
            if admin and bid.startswith("daily-"):
                result = daily.detail(bid)
                check(result, "not_found", "未找到自动任务记录", 404)
                return dict(result, template=daily.template())
            with store.db() as db:
                return batch_dto(
                    db, access(actor, db.execute("SELECT * FROM batches WHERE id=?", (bid,)).fetchone())
                )
    if verb == "POST":
        if path == "/templates":
            return store.save(actor, body)
        if path == "/recut-preview":
            return recut.preview(store, actor, body)
        if path == "/preview":
            return store.preview(actor, body)
        if path == "/batches":
            return store.create(actor, body)
        parts = path.split("/")
        if len(parts) == 4 and parts[1] == "batches" and parts[3] in ("retry", "approve"):
            return store.change(actor, parts[2], parts[3], body)
    raise Fault("not_found", "接口不存在", 404)
