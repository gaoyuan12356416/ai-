"""Read only commercial signals. Only provider project 2 may supply candidate shows."""

import collections
import datetime as dt
import math
from common import LANG, load, now, require, save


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


def recommendations(rt, day, ts):
    """Read exactly one complete Beijing-day snapshot of the social ranking."""
    require(day == ts.date().isoformat(), "not today's ranking")
    page, seen, listed, missing = 1, set(), {}, []
    while True:
        res = rt.ct.recommendations(dict(query_date=day, project_type=2, page_size=100, page_index=page))
        if page == 1:
            total, stamp = res["total"], res["fetched_at"]
            fetched = dt.datetime.fromisoformat(stamp.replace("Z", "+00:00"))
            require(fetched.tzinfo and fetched.astimezone(ts.tzinfo).date() == ts.date(), "stale ranking")
        require(res["query_date"] == day and res["project_type"] == 2 and res["page_index"] == page
                and res["fetched_at"] == stamp and res["total"] == res["source_total"] == total
                and len(res["list"]) == min(100, total - len(seen)), "incomplete ranking")
        require(not res.get("resource_mapping_error"), "ranking mapping unavailable")
        for r in res["list"]:
            sid, code = str(r["story_id"]), str(r.get("resource_id") or "").strip()
            require(sid and sid not in seen, "duplicate ranking entry")
            seen.add(sid)
            if not code:
                missing.append(sid)
                continue
            listed[sid] = dict(rec_day=day, rec_resource=code, rec_age=0, listed=True,
                               rec_grade=r.get("recommend_grade") or "", rec_tags=str(r.get("tags") or "")[:180])
        if len(seen) == total:
            return listed, missing, stamp
        page += 1


def update_board(meta, listed, missing, stamp):
    # Retain earlier additions even if the ranking changes order or removes a show.
    members = dict(meta.get("listed", {}))
    for sid, entry in listed.items():
        if sid in members and members[sid]["rec_resource"] != entry["rec_resource"]:
            missing.append(sid)
        else:
            members[sid] = entry
    groups = collections.defaultdict(set)
    for sid, entry in members.items():
        groups[entry["rec_resource"]].add(sid)
    quotas = {code: min(3, max(2, len(ids))) for code, ids in groups.items()}
    meta.update(listed=members, resources=quotas, target=sum(quotas.values()), board_at=stamp,
                unmapped=missing, board_error="")


def variants(db, meta):
    """Expand a recommended resource only within the same Mobo app and social catalog."""
    from features.moboreels_library.db import _literal

    codes = list(meta["resources"])
    entries = dict(meta["listed"])
    for i in range(0, len(codes), 200):
        values = ",".join(_literal(v) for v in codes[i:i+200])
        hits = db._read("SELECT DISTINCT JSON_OBJECT('sid',content_id,'code',series_code) "
                        "FROM kunlunads_dev.ads_drama_info FORCE INDEX(scoo) "
                        "WHERE app_id=2373 AND series_code IN (" + values + ")")
        candidates = {str(r["sid"]) for r in hits if r["code"] in meta["resources"]}
        ids = sorted(candidates - entries.keys())
        for start in range(0, len(ids), 250):
            for sid, code in db.recommendation_resource_ids(ids[start:start+250]).items():
                if code in meta["resources"]:
                    entries[sid] = dict(rec_day=meta["board_day"],rec_resource=code,rec_age=0,listed=False)
    return entries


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
    return round(paid + social + freshness, 3)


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
        if x.get("rec_age") != 0:
            continue
        x["resource"] = x.get("rec_resource") or ""
        x["lane"] = "推荐"
        x["score"] = score(x)
        x["priority"] = round(x["score"] - min(32, previous.get(sid, 0) * 16), 3)
        out.append(x)
    return sorted(out, key=lambda x: (not x.get("listed"), -x["priority"], -min(x["pay"],10),x["sid"]))


def candidates(rt, meta, ts, signals, history):
    db = rt.cat.db
    try:
        entries = variants(db, meta)
    except Exception as exc:
        # Ranking rows already have a resolved ID. Auxiliary languages can wait.
        signals["warnings"].append("variants " + type(exc).__name__)
        entries = meta["listed"]
    ids = sorted(sid for sid in entries if sid.isdigit())
    catalog = {}
    for j in range(0, len(ids), 240):
        catalog.update(db.read_catalog_ids(ids[j:j+240]))
    feeds = []
    if not signals.get("ranked_at") and catalog:
        for fn in (ads, metrics):
            try:
                feed, info = fn(rt, ts.date())
                signals.update(info)
                feeds.append(feed)
            except Exception as exc:
                signals["warnings"].append(fn.__name__ + " " + type(exc).__name__)
        signals["ranked_at"] = ts.isoformat()
    return rank_pool(catalog, feeds+[entries], {k:len(v) for k,v in history.items()}, ts)


def refresh(rt, folder, meta, history, ts, *, preview=False):
    from mobo_editor import selection

    listed, missing, stamp = recommendations(rt, meta["board_day"], ts)
    update_board(meta, listed, missing, stamp)
    if not preview:
        save(folder / "meta.json", meta)
    signals = load(folder / "signals.json", {}) if not preview else {}
    signals.update(as_at=ts.isoformat(), recommendations_today=len(meta["listed"]),
                   resources=len(meta["resources"]), target=meta["target"], warnings=signals.get("warnings", []))
    queue = load(folder / "queue.json", []) if not preview else []
    # Poll the inexpensive ranking independently of the hourly catalog sync.
    hour = ts.strftime("%Y%m%d%H")
    if meta["resources"] and (not queue or signals.get("mapped") != sorted(meta["listed"]) or signals.get("hour") != hour):
        rows = candidates(rt, meta, ts, signals, history)
        # Never reorder or overwrite a reserved row. Stable positions determine scratch paths.
        known = {r["sid"] for r in queue}
        additions = [r for r in rows if r["sid"] not in known]
        if additions and not queue and not preview:
            save(folder / "signals.json", signals)
            try:
                additions = selection(folder, additions)
            except Exception as exc:
                signals["warnings"].append("selection " + type(exc).__name__)
        queue.extend(additions)
        signals.update(hour=hour, mapped=sorted(meta["listed"]), eligible=len(queue), available_resources=len({r["resource"] for r in queue}))
        save(folder / "pool.json", queue)
        if not preview:
            save(folder / "queue.json", queue)
    signals["warnings"] = list(dict.fromkeys(signals["warnings"]))
    save(folder / "signals.json", signals)
    return queue


def select(rt, folder):
    ts = now()
    meta = dict(board_day=ts.date().isoformat())
    return refresh(rt, folder, meta, {}, ts, preview=True)
