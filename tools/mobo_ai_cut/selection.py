"""Read only commercial signals. Only provider project 2 may supply candidate shows."""

import collections
import datetime as dt
import math
from common import LANG, now, require, save


def metrics(rt, today):
    from collector import ReadOnlyReports, ReadOnlyClicks
    from features.moboreels_library.effects import Effects

    s = rt.settings
    ef = Effects(s, ReadOnlyReports(s), ReadOnlyClicks(s.data_dir / "clicks.sqlite3"))
    ef._remember = lambda *a: None
    daily = ef.query(
        dict(date_from=str(today - dt.timedelta(days=30)), date_to=str(today), group_by="story,day"),
        dict(tenant_key="system", user_id="moboreels-daily-report", name="Mobo 收入日报", is_admin=True),
    )
    days = {
        x["date"] for x in daily["trend"] if x["date"] < str(today) and x["ads_synced"] and x["orders_synced"]
    }
    require(len(days) > 0, "no synchronized day")
    seven = sorted(days)[-7:]
    by = collections.defaultdict(collections.Counter)
    for rec in daily["list"]:
        dims = {d["key"]: str(d["value"]) for d in rec["dimensions"]}
        day = dims["day"]
        sid = dims["story"]
        if not sid.isdigit():
            continue
        x = by[sid]
        if day in days:
            x["rev30"] += float(rec["total_revenue_usd"])
            if day in seven:
                x["rev7"] += float(rec["total_revenue_usd"])
                x["paid7"] += int(rec["order_recharge_count"])
                x["click7"] += int(rec["clicks"])
        elif day == str(today):
            x["net_today"] += float(rec["order_net_usd"])
    dates = {k: daily[k] for k in ("last_success_at", "ad_data_as_of", "order_data_as_of", "queried_at")}
    dates.update(complete_days=len(days), recent_dates=seven)
    return by, dates


def ads(rt, today):
    start = str(today - dt.timedelta(days=6))
    rows = rt.q(
        """SELECT JSON_ARRAY(data_source_id,MAX(updated_at),MAX(dt),SUM(spend),SUM(purchase),
          SUM(af_revenue0),SUM(CASE WHEN dt='%s' THEN spend ELSE 0 END), COUNT(DISTINCT NULLIF(series_code,'')),MAX(series_code))
          FROM DB.ads_custom_source_insight FORCE INDEX(pss)
          WHERE product='moboreels' AND dt BETWEEN '%s' AND '%s'
          GROUP BY data_source_id HAVING SUM(spend)>0 ORDER BY SUM(spend) DESC LIMIT 5000"""
        % (today, start, today)
    )
    out = {}
    for sid, at, day, cost, n, rev, live, ncodes, res in rows:
        if str(sid).isdigit():
            out[str(sid)] = dict(
                spend7=float(cost),
                buys7=int(n or 0),
                af0=float(rev or 0),
                spend_today=float(live or 0),
                ad_day=day,
                resource=res if ncodes == 1 else "",
            )
    require(out, "no paid insights")
    return out, {
        "ad_update": max(str(r[1]) for r in rows),
        "ad_day": max(str(r[2]) for r in rows),
        "ad_versions": len(out),
    }


def recommendations(rt, today):
    out = {}
    for off in range(3):
        day = str(today - dt.timedelta(days=off))
        page = 1
        while True:
            res = rt.ct.recommendations(dict(query_date=day, project_type=2, page_size=100, page_index=page))
            for r in res["list"]:
                out.setdefault(
                    r["story_id"],
                    dict(
                        rec_day=day,
                        rec_grade=r["recommend_grade"] or "",
                        rec_tags=str(r.get("tags") or "")[:180],
                        rec_resource=r.get("resource_id", ""),
                        rec_age=off,
                    ),
                )
            if page * 100 >= res["total"]:
                break
            page += 1
    return out, {
        "recommendations_today": sum(r["rec_age"] == 0 for r in out.values()),
        "recommendations_3d": len(out),
    }


def score(x):
    scale = lambda v, ref: min(1, math.log1p(max(0, v)) / math.log1p(ref))
    spend = x.get("spend7", 0)
    recovery = (x.get("af0", 0) + 8) / (spend + 30)
    paid = (
        10 * scale(spend, 2200)
        + 12 * scale(x.get("buys7", 0), 45)
        + 10 * min(1, recovery / 0.65) * min(1, spend / 75)
        + 5 * scale(x.get("spend_today", 0), 450)
    )
    social = (
        15 * scale(x.get("rev7", 0), 160)
        + 9 * scale(x.get("paid7", 0), 18)
        + 6 * scale(x.get("rev30", 0), 400)
        + 4 * scale(x.get("net_today", 0), 30)
    )
    days = x["age"]
    freshness = 10 * math.exp(-max(days, 0) / 7) if days is not None else 0
    recommend = {0: 19, 1: 12, 2: 7}.get(x.get("rec_age"), 0)
    return round(paid + social + freshness + recommend, 3)


def rank_pool(catalog, signals, previous, ts):
    out = []
    for r in catalog.values():
        sid = str(r["story_id"])
        lang = r["lang_id"]
        if (
            not sid.isdigit()
            or r["is_show"] != 1
            or lang not in LANG
            or not r.get("story_name")
            or int(r.get("payepisfrom") or 0) < 2
        ):
            continue
        pub = r.get("source_publish_time")
        try:
            date = dt.datetime.fromisoformat(pub).replace(tzinfo=ts.tzinfo)
            if date > ts:
                continue
            age = (ts.date() - date.date()).days
        except (TypeError, ValueError):
            age = None
        x = dict(
            sid=sid,
            lang_id=lang,
            lang=LANG[lang][0],
            name=r["story_name"],
            pay=int(r["payepisfrom"]),
            published=pub,
            age=age,
            synopsis=(r.get("introduce") or "")[:1100],
            tags=(r.get("c_name") or "")[:160],
            voice=r.get("audio_type_text"),
            region=r.get("local_type_text"),
        )
        for source in signals:
            x.update(source.get(sid, {}))
        x["resource"] = x.get("resource") or x.get("rec_resource") or ""
        x["lane"] = (
            "推荐"
            if "rec_age" in x
            else "新剧"
            if age is not None and age <= 7
            else "近期转化"
            if x.get("buys7") or x.get("paid7")
            else "历史表现"
        )
        x["score"] = score(x)
        x["priority"] = round(x["score"] - min(32, previous.get(sid, 0) * 16), 3)
        out.append(x)
    ordered = sorted(out, key=lambda x: (-x["priority"], -min(x["pay"], 10), x["sid"]))
    lanes = {
        g: collections.deque(x for x in ordered if x["lane"] == g)
        for g in ("新剧", "推荐", "近期转化", "历史表现")
    }
    lanes["综合"] = collections.deque(ordered)
    cycle = [
        "综合",
        "推荐",
        "近期转化",
        "综合",
        "新剧",
        "综合",
        "近期转化",
        "综合",
        "推荐",
        "综合",
        "新剧",
        "综合",
        "历史表现",
    ]
    ranked = []
    taken = set()
    while len(ranked) < len(out):
        for g in cycle:
            q = lanes[g]
            while q and q[0]["sid"] in taken:
                q.popleft()
            if q:
                x = q.popleft()
                ranked.append(x)
                taken.add(x["sid"])
    return ranked


def select(rt, folder):
    from features.moboreels_library.db import CATALOG_TABLE

    ts = now()
    today = ts.date()
    meta = {"as_at": ts.isoformat(), "warnings": []}
    feeds = []
    for fn in [ads, metrics, recommendations]:
        try:
            feed, info = fn(rt, today)
            meta.update(info)
            feeds.append(feed)
        except Exception as exc:
            meta["warnings"].append(fn.__name__ + " " + type(exc).__name__)
            feeds.append({})
    require(any(feeds[:2]), "both outcome feeds missing")
    db = rt.cat.db
    fresh = db._read(
        "SELECT JSON_ARRAY(story_id) FROM "
        + CATALOG_TABLE
        + " WHERE "
        + db._scope()
        + " AND is_show=1 AND payepisfrom>1 AND source_publish_time BETWEEN '%s' AND '%s' ORDER BY source_publish_time DESC LIMIT 1100"
        % (today - dt.timedelta(days=7), ts.strftime("%Y-%m-%d %H:%M:%S"))
    )
    ids = {str(r[0]) for r in fresh}
    for d in feeds:
        ids.update(d)
    sids = sorted(s for s in ids if s.isdigit())
    cat = {}
    for j in range(0, len(sids), 240):
        cat.update(db.read_catalog_ids(sids[j : j + 240]))
    prev = rt.q("""SELECT JSON_ARRAY(data_source_id,COUNT(*)) FROM DB.ads_custom_source
        WHERE product='社媒moboreel' AND created_at>=DATE_SUB(NOW(),INTERVAL 7 DAY)
        AND name LIKE 'CODEX!_MOBO!_%' ESCAPE '!' AND remark LIKE 'creator=Codex | batch=%%' AND is_delete=0
        GROUP BY data_source_id LIMIT 1000""")
    rows = rank_pool(cat, feeds, {str(a): int(b) for a, b in prev}, ts)
    require(rows, "empty eligible catalog")
    meta.update(
        eligible=len(rows),
        previous_versions=len(prev),
        lanes=dict(collections.Counter(x["lane"] for x in rows[:50])),
        top50_ads=sum("spend7" in r for r in rows[:50]),
        top50_direct=sum("rev7" in r for r in rows[:50]),
        first50_new=sum((r["age"] is not None and r["age"] <= 7) for r in rows[:50]),
    )
    save(folder / "signals.json", meta)
    save(folder / "pool.json", rows)
    return rows
