"""Read yesterday's count refresh directly from the same UTC insight table as the report."""
from datetime import date, timedelta

from features.social_analytics.adapters import PLATFORMS
from features.social_analytics.routes import query_rows
from features.youtube_daily_report.collector import read_settings


SITES = sorted({source["site_id"] for platform in PLATFORMS.values() for source in platform["sources"]})


def check_counts(day, env_path):
    target = date.fromisoformat(day)
    closed = target + timedelta(days=1)
    sites = ",".join("'%s'" % site for site in SITES)
    # An in-progress refresh can have both yesterday's and today's update times
    # in one site. Zero is a valid metric once the count rows have been refreshed.
    sql = f"""SELECT HEX(JSON_OBJECT('site',site_id,'rows',COUNT(*),
        'pending_rows',SUM(CASE WHEN updated_at >= '{closed} 00:00:00' THEN 0 ELSE 1 END),
        'last_update_utc',CAST(MAX(updated_at) AS CHAR),
        'clicks',SUM(clicks),'views',SUM(views),'installs',SUM(installs)))
        FROM kunlunads_dev.ads_facebook_page_insight FORCE INDEX(sd)
        WHERE dt='{target}' AND site_id IN ({sites})
          AND (clicks IS NOT NULL OR views IS NOT NULL OR installs IS NOT NULL)
        GROUP BY site_id"""
    settings = read_settings(env_path)
    settings["SOCIAL_ANALYTICS_STATEMENT_TIMEOUT_MS"] = 20000
    evidence = {str(row["site"]): row for row in query_rows(settings, sql, len(SITES))}
    waiting = []
    for site in SITES:
        row = evidence.get(site)
        if (not row or row["pending_rows"] != 0 or
                any(row[field] is None for field in ("clicks", "views", "installs"))):
            waiting.append(site)
    return evidence, waiting


def check_income(day, env_path):
    """Use the five billing sites, independent of install counts and per-user revenue."""
    from features.social_analytics.bill_income import FIRST_DAY, window
    from . import h5_revenue

    if day < FIRST_DAY:
        return {}, []
    start, stop = window(day)
    sites = ",".join("'%s'" % site for site in SITES)
    sql = f"""SELECT HEX(JSON_OBJECT('site',site_id,
        'orders',COUNT(IF(event_name='af_purchase',1,NULL)),
        'ads',COUNT(IF(event_name='ad_revenue',1,NULL)),
        'last',CAST(MAX(updated_at) AS CHAR),
        'stale',COUNT(IF(updated_at<FROM_UNIXTIME({stop}),1,NULL)),
        'iap',CAST(SUM(IF(event_name='af_purchase',event_revenue_usd,0))*10000 AS SIGNED),
        'iaa',CAST(SUM(IF(event_name='ad_revenue',event_revenue_usd,0))*10000 AS SIGNED)))
        FROM kunlunads_dev.ads_drama_bills FORCE INDEX(idx_site_event_name_time)
        WHERE site_id IN ({sites}) AND event_name IN ('af_purchase','ad_revenue')
          AND event_time>={start} AND event_time<{stop} GROUP BY site_id"""
    if day >= h5_revenue.FIRST_DAY:
        sql += f""" UNION ALL SELECT HEX(JSON_OBJECT('site','h5','feed',COUNT(*),
            'stale',COUNT(IF(updated_at<FROM_UNIXTIME({stop}),1,NULL)),
            'iap',CAST(SUM(IF(BINARY campaign_name='gyshemei',revenue_iap_d0,0))*100 AS SIGNED),
            'iaa',CAST(SUM(IF(BINARY campaign_name='gyshemei',revenue_iaa_d0,0))*100 AS SIGNED)))
            FROM {h5_revenue.SOURCE} WHERE dt='{date.fromisoformat(day):%Y%m%d}'"""
    settings = read_settings(env_path)
    settings["SOCIAL_ANALYTICS_STATEMENT_TIMEOUT_MS"] = 20000
    evidence = {str(r["site"]): r for r in query_rows(settings, sql, len(SITES) + 1)}
    waiting = [s for s in SITES if s not in evidence or not evidence[s]["ads"] or evidence[s]["stale"]]
    if not any(evidence.get(s, {}).get("orders") for s in SITES):
        waiting.append("af_purchase")
    if day >= h5_revenue.FIRST_DAY:
        h5 = evidence.get("h5", {})
        if not h5.get("feed") or h5["stale"]:
            waiting.append("h5")
    return evidence, waiting


def require_income(report, evidence):
    """The card, including a prepared card, must cover the checked sources."""
    if not evidence:
        return
    billing = report["quality"].get("billing", {})
    if (billing.get("state") != "complete"
            or set(billing.get("iaa_sites", [])) != set(SITES)
            or billing.get("raw", {}).get("payment_orders") != sum(evidence[s]["orders"] for s in SITES)):
        raise ValueError("daily_report_income_pending")
    if "h5" in evidence:
        h5 = billing.get("h5", {})
        if (h5.get("state") not in ("matched", "no_match")
                or any(h5.get(k + "_cents") != evidence["h5"][k] for k in ("iap", "iaa"))):
            raise ValueError("daily_report_income_pending")
