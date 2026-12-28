"""Match H5 public campaigns to the original immutable publishing identities."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
import logging
import os
from pathlib import Path
import sqlite3

from features.social_analytics.backend_scope import eligible
from features.social_analytics.bill_income import SITES
from features.social_analytics.routes import query_source_rows
from features.social_analytics.tiktok import campaign_key
from features.social_analytics.tiktok_scope import UNASSIGNED
from . import h5_revenue as h5


def read(app, day):
    rows = query_source_rows(app, h5.statement(day), h5.MAX_ROWS)
    stat, groups = h5.summarize(rows)
    campaigns = [r for r in groups if r["iap"] or r["iaa"]]
    return stat, campaigns, registry(day, [r["cid"] for r in campaigns])


def registry(day, ids):
    """One incoming ID maps to one original, never fan out a stat row to multiple paths."""
    keys = sorted({k for k in ids if k})
    if not keys:
        return {}
    path = Path(os.environ.get("AI_PUBLIC_ID_DATABASE", "/mnt/data-disk/ai-public-links/state/ids.sqlite3"))
    end = int((datetime.fromisoformat(day).replace(tzinfo=timezone.utc) + timedelta(days=1)).timestamp())
    # A browser-scoped web trial ID is only a lookup alias. Preserve the original
    # receipt and resolve the frozen public identity before attributing income.
    alias_path = Path(os.environ.get("DW_GLOBAL_AB_DB", "/mnt/data-disk/dw-global-ab-20261228/state/ab.sqlite3"))
    aliases = {}
    try:
        if not alias_path.is_file():
            raise FileNotFoundError()
        with closing(sqlite3.connect(alias_path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)) as ab:
            for off in range(0, len(keys), 400):
                batch = keys[off:off+400]
                marks = ",".join("?" for _ in batch)
                aliases.update(ab.execute(
                    f"SELECT l.alias,l.public FROM links l JOIN visits v USING(visitor) "
                    f"WHERE v.arm='B' AND l.at<? AND l.alias IN ({marks})", [end, *batch]))
    except FileNotFoundError:
        pass
    except sqlite3.Error:
        logging.warning("H5 trial aliases unavailable. Unmatched campaigns stay unassigned.")
    requested = set(keys)
    keys = sorted(requested.union(aliases.values()))
    result = {}
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=6)) as db:
        db.row_factory = sqlite3.Row
        for offset in range(0, len(keys), 400):
            batch = keys[offset:offset+400]
            params = ",".join("?" for _ in batch)
            sql = f"""SELECT public,site,original,name,page,material FROM links l
                WHERE l.public IN ({params}) AND l.created < ?
                AND EXISTS(SELECT 1 FROM paths p WHERE p.identity=l.identity)
                AND NOT EXISTS(SELECT 1 FROM meta WHERE key='mobo:'||l.identity)"""
            for r in db.execute(sql, [*batch, end]):
                result[r["public"]] = dict(r)
    for alias, public in aliases.items():
        if alias in result:
            logging.warning("Ambiguous H5 trial ID left unassigned.")
            del result[alias]
            continue
        if public in result:
            result[alias] = result[public]
    return {k: v for k, v in result.items() if k in requested}


def match(link, index, resolved, day):
    if not link or link["site"] not in SITES:
        return None
    platform, site = SITES[link["site"]], link["site"]
    cid = link["original"]
    if platform == "tiktok":
        cid = campaign_key(cid, link["name"])
    key = platform, site, cid
    owner = resolved.get(key)
    if not owner or owner["owner"] == UNASSIGNED:
        return None
    for r in index[key]:
        if not eligible(r, day) or r.get("excluded"):
            continue
        if platform == "facebook":
            frozen = r.get("effect_source") or {}
            if (str(frozen.get("adset_id", "")), str(frozen.get("ad_id", ""))) != (link["page"], link["material"]):
                continue
        return owner["tenant"], owner["owner"], platform, site
    return None


def integrate(payload, day, index, resolved, financials, bucket_type, known):
    """Keep unknowns visible without inventing app installs, distinct users or orders."""
    summary, rows, links = payload
    unmatched = 0
    unmatched_keys = 0
    assigned = 0
    for row in rows:
        link = links.get(row["cid"])
        who = match(link, index, resolved, day)
        amount = row["iap"] + row["iaa"]
        part = bucket_type(revenue_cents=amount, iaa_cents=row["iaa"], h5_cents=amount)
        financials["raw"].merge(part)
        if not who or (known is not None and who[:3] not in known):
            unmatched += amount
            unmatched_keys += 1
            financials["outside"][("h5", "unresolved_h5_campaign")].merge(part)
            continue
        tenant, user, platform, site = who
        assigned += amount
        for bucket in (financials["total"], financials["owners"][(tenant, user)],
                       financials["groups"][(tenant, user, platform)], financials["platforms"][platform],
                       financials["sites"][site]):
            bucket.merge(part)
        if platform == "tiktok":
            financials["tt_attributed"].merge(part)
    if assigned + unmatched != summary["gross_cents"]:
        raise ValueError("h5_reconciliation")
    financials["h5"] = dict(summary, assigned_cents=assigned, unassigned_cents=unmatched,
                              unassigned_campaigns=unmatched_keys)
