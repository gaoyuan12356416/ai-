"""Story recaps share the producer's frozen board and the publisher's receipts."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3

from ai_video_editing.runtime import Fault, check
from . import recut_schedule
from .recap_voice import PROFILES

STYLE = "story_recap"
VOICE_RATE = 1.15
PRODUCTS = {"moboreels": (3642, "mobo_recommended"), "dramawave": (3214, "dw_top100")}
TZ = timezone(timedelta(hours=8))
MOBO = Path("/mnt/data-disk/mobo-ai-cut/days")
DRAMA = Path("/mnt/data-disk/drama-pay-rank/rank.sqlite3")


def normalize(data, cfg):
    catalog = cfg["catalog"]
    check(catalog in PRODUCTS and PRODUCTS[catalog][0] == cfg["product_id"],
          "product", "剧情解说请选 MoboReels 或 DramaWave 社媒产品")
    check(cfg["free_only"] and cfg["distribution"] == "total"
          and cfg["mode"] == "independent" and cfg["intake"] == "auto",
          "config", "剧情解说使用免费集，每剧独立制作，检查通过后自动入库")
    raw = data.get("recut", {})
    check(isinstance(raw, dict), "config", "请检查选剧与发布设置")
    p = dict(source=PRODUCTS[catalog][1], daily=raw.get("daily", 1))
    check(type(p["daily"]) is int and 1 <= p["daily"] <= 100, "count", "每次选剧数为 1–100 部")
    # Older editors always submitted ["en"]. The selected episode version owns the language.
    cfg.update(recut=p, languages=[], voice_rate=VOICE_RATE, default_count=1)


def for_target(cfg, target):
    """Project one frozen binding into the same contract as a single-platform order."""
    dests=cfg.get("destinations", {})
    lane=target["channel"]
    return dict(cfg, recut=dict(cfg["recut"], **target),
                destination=dests.get(lane+":"+target["template"],dests.get(lane)))


def shared_duration(cfg):
    low, high = cfg["min_seconds"], cfg["max_seconds"]
    destinations = cfg.get("destinations") or {"single": cfg["destination"]}
    for dest in destinations.values():
        if cfg.get("edit_mode") != "parent_v1" and dest.get("minimum"):
            low = max(low or 0, int(dest["minimum"]))
        if dest.get("maximum"):
            ceiling = int(dest["maximum"])
            high = min(high, ceiling) if high is not None else ceiling
    check(high is None or low is None or low <= high, "duration",
          "所选平台没有共同可用的成片时长，请调整时长或发布模板", 409)
    return low, high


def board(catalog, day, languages=(), *, ranked_languages=None):
    date = day.isoformat()
    if catalog == "moboreels":
        # The existing project-2 producer verifies pagination, freshness and resource IDs.
        meta = json.loads((MOBO / day.strftime("%Y%m%d") / "meta.json").read_bytes())
        check(meta.get("board_day") == date and meta.get("board_at") and not meta.get("board_error"),
              "ranking", "今日 Mobo 社媒推荐榜尚未就绪", 503)
        preferred = {}
        for sid, entry in meta["listed"].items():
            rid = str(entry.get("rec_resource") or "")
            if rid and entry.get("rec_day") == date and entry.get("listed"):
                preferred.setdefault(rid, []).append(str(sid))
        return meta["board_at"], preferred, {}
    with closing(sqlite3.connect(DRAMA.as_uri() + "?mode=ro", uri=True, timeout=4)) as db:
        row = db.execute("SELECT fetched_at,payload FROM snapshots WHERE date=?", (date,)).fetchone()
    check(row, "ranking", "今日 DramaWave 付费 TOP100 尚未更新", 503)
    ranks = {}
    from .sources import code
    wanted = {code(v) for v in languages}
    for item in sorted(json.loads(row[1])["list"], key=lambda x: x["rank"]):
        if item["date"] == date and (not wanted or code(item["language_code"]) in wanted) and 1 <= item["rank"] <= 100:
            ranks.setdefault(item["series_key"], item["rank"])
            if ranked_languages is not None:
                ranked_languages.setdefault(item["series_key"], code(item["language_code"]))
    return row[0], {key: [key] for key in ranks}, ranks


def preview(store, cfg, day, *, scheduled=False):
    ranked_languages = {}
    cfg = dict(cfg, languages=[])
    try:
        stamp, preferred, ranks = board(cfg["catalog"], day, ranked_languages=ranked_languages)
    except (OSError, sqlite3.Error, ValueError, KeyError) as exc:
        raise Fault("ranking", "今日榜单暂不可读取，请稍后重试", 503) from exc
    check(preferred, "ranking", "今天暂无可匹配的榜单剧目", 503)
    ids = list(preferred)
    choices, used = [], set()
    lookup = "resource" if cfg["catalog"] == "moboreels" else "ranked_free"
    # Prioritize new stories without excluding an eligible repeat from manual selection.
    with store.db() as db:
        recent = {r[0] for r in db.execute("""SELECT DISTINCT json_extract(t.target,'$.input_id')
            FROM targets t JOIN batches b ON b.id=t.batch
            WHERE json_extract(b.config,'$.id')=? AND b.created>=? AND (t.done=0 OR EXISTS
            (SELECT 1 FROM outputs o WHERE o.target=t.id AND json_extract(o.output,'$.status')='ready'))""",
            (cfg["id"], (day - timedelta(days=7)).isoformat()))}
    count = min(cfg["recut"]["daily"], cfg.get("max_materials", 100))
    if scheduled:
        ids.sort(key=lambda key: key in recent)
    width = 20 if scheduled else 320
    for pos in range(0, len(ids), width):
        if scheduled and len(choices) >= count:
            break
        keys = ids[pos:pos+width]
        rows = store.sources._lookup(cfg["catalog"], lookup, keys)
        for key in keys:
            variants = store.sources._versions(cfg, rows.get(key, []))
            available = [v for v in variants if not v["error"] and v["content_id"] not in used
                         and v["language"] in PROFILES and v["episodes"]
                         and (key not in ranked_languages or v["language"] == ranked_languages[key])]
            if not available:
                continue
            order = {cid: i for i, cid in enumerate(preferred[key])}
            best = min(available, key=lambda v: (v["content_id"] not in order, -len(v["episodes"]),
                                                 order.get(v["content_id"], len(order))))
            used.add(best["content_id"])
            store.sources._allocate([best], key, 0, False)
            best.update(rank=ranks.get(key), recent=key in recent)
            choices.append(best)
    for v in sorted(choices, key=lambda x: x["recent"])[:count]:
        v["count"] = 1
    return choices, dict(day=day.isoformat(), fetched_at=stamp, total=len(ids), available=len(choices),
                         source=cfg["recut"]["source"], selected=sum(v["count"] for v in choices))


def scheduled(store, actor, cfg, day, slot, at):
    view = store.preview(actor, {"template_id": cfg["id"], "version": cfg["version"]}, scheduled=True)
    items = [dict(key=v["key"], count=1) for v in view["items"] if v["count"]]
    check(items and view["board_summary"]["day"] == day.isoformat(), "ranking", "今日暂无符合条件的免费剧", 503)
    info = dict(day=day.isoformat(), slot=slot, scheduled_at=at)
    return store.create(actor, dict(operation_id=recut_schedule.operation_id(cfg["id"], info),
                                    token=view["token"], items=items), recut=info)
