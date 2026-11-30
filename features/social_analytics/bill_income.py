"""Settled social revenue in USD cents, by UTC event date and frozen source IDs."""
from datetime import date, datetime, timedelta, timezone


FIRST_DAY = "2026-11-23"
SITES = {"2049": "facebook", "2310": "facebook", "2116": "x", "2284": "youtube", "2250": "tiktok"}


def window(day):
    start = datetime.combine(date.fromisoformat(day), datetime.min.time(), timezone.utc)
    return int(start.timestamp()), int((start + timedelta(days=1)).timestamp())


def by_campaign(day, site, *, provisional_purchases=False, bill_slice=None):
    platform = SITES[site]
    start, stop = window(day)
    provenance = ("'adset_id',MIN(adset_id),'ad_id',MIN(ad_id)," if platform == "facebook" else "")
    groups = "BINARY campaign_id" + (",BINARY adset_id,BINARY ad_id" if platform == "facebook" else "")
    if platform == "tiktok":
        groups = "BINARY COALESCE(campaign_id,''),BINARY COALESCE(campaign,'')"
        provenance = "'campaign',MIN(campaign),"
    if platform == "tiktok" or bill_slice is not None:
        provenance += """'iap_usd_1e4',CAST(COALESCE(SUM(IF(event_name='af_purchase',event_revenue_usd,0)),0)*10000 AS SIGNED),
            'iaa_usd_1e4',CAST(COALESCE(SUM(IF(event_name='ad_revenue',event_revenue_usd,0)),0)*10000 AS SIGNED),"""
    table = "ads_drama_bills_t0" if provisional_purchases else "ads_drama_bills"
    events = "event_name='af_purchase'" if provisional_purchases else "event_name IN ('af_purchase','ad_revenue')"
    if bill_slice is not None:
        event, lower, upper = bill_slice
        if event not in ('af_purchase', 'ad_revenue'):
            raise ValueError("invalid bill event")
        events = f"event_name='{event}'"
        if lower and upper and lower[0] == upper[0]:
            events += f" AND event_time={lower[0]} AND id>={lower[1]} AND id<{upper[1]}"
        else:
            if lower:
                ts, pk = lower
                events += f" AND (event_time>{ts} OR (event_time={ts} AND id>={pk}))"
            if upper:
                ts, pk = upper
                events += f" AND (event_time<{ts} OR (event_time={ts} AND id<{pk}))"
    return f"""SELECT HEX(JSON_OBJECT('date','{day}','site_id','{site}','platform','{platform}',
        'campaign_id',MIN(campaign_id),{provenance}
        'iap_cents',CAST(SUM(IF(event_name='af_purchase',event_revenue_usd,0))*100 AS SIGNED),
        'iaa_cents',CAST(SUM(IF(event_name='ad_revenue',event_revenue_usd,0))*100 AS SIGNED),
        'ad_events',SUM(event_name='ad_revenue'),'purchase_events',SUM(event_name='af_purchase'),
        'updated_at',CAST(MAX(updated_at) AS CHAR)))
        FROM kunlunads_dev.{table} FORCE INDEX(idx_site_event_name_time)
        WHERE site_id='{site}' AND {events}
          AND event_time >= {start} AND event_time < {stop}
        GROUP BY {groups}"""


def rounded_cents(value):
    cents = (abs(value) + 50) // 100
    return -cents if value < 0 else cents


def daily_campaign_bills(query, day, site, *, provisional_purchases=False):
    if SITES[site] != 'facebook':
        return query([by_campaign(day, site, provisional_purchases=provisional_purchases)])

    # Thousands of ad bills can have the very same UTC timestamp. Plan cuts
    # from the covering (site, event, time, primary key) index alone. Both
    # open ends are preserved so inserts between planning and reading count.
    start, stop = window(day)
    table = "ads_drama_bills_t0" if provisional_purchases else "ads_drama_bills"
    events = ('af_purchase',) if provisional_purchases else ('af_purchase', 'ad_revenue')
    plans = [f"""SELECT HEX(JSON_OBJECT('event','{event}','ts',event_time,'pk',MIN(id),'n',COUNT(*)))
        FROM kunlunads_dev.{table} FORCE INDEX(idx_site_event_name_time)
        WHERE site_id='{site}' AND event_name='{event}' AND event_time>={start} AND event_time<{stop}
        GROUP BY event_time,id DIV 512 ORDER BY event_time,MIN(id)""" for event in events]
    buckets = query(plans)
    statements = []
    for event in events:
        cuts = [None]
        size = 0
        for bucket in buckets:
            if bucket['event'] != event:
                continue
            if size + bucket['n'] > 1024:
                cuts.append((int(bucket['ts']), int(bucket['pk'])))
                size = 0
            size += bucket['n']
        cuts.append(None)
        statements.extend(by_campaign(day, site, provisional_purchases=provisional_purchases,
                                      bill_slice=(event, lo, hi)) for lo, hi in zip(cuts, cuts[1:]))
    # Actual money and counts are read in one repeatable-read transaction.
    # Round once per daily identity, after combining its exact bill units.
    groups = {}
    for row in query(statements):
        key = (row['campaign_id'], row['adset_id'], row['ad_id'])
        if key not in groups:
            groups[key] = row.copy()
        else:
            target = groups[key]
            for field in ('iap_usd_1e4', 'iaa_usd_1e4', 'ad_events', 'purchase_events'):
                target[field] += row[field]
            target['updated_at'] = max(target['updated_at'], row['updated_at'])
    for row in groups.values():
        for field in ('iap', 'iaa'):
            row[field + '_cents'] = rounded_cents(row.pop(field + '_usd_1e4'))
    return list(groups.values())


def allocate_tiktok_cents(bills, fields=('iap', 'iaa')):
    """Allocate each day's exact site/event total to frozen ID + campaign groups."""

    for field in fields:
        units, cents = field + '_usd_1e4', field + '_cents'
        for row in bills:
            row[cents] = rounded_cents(row[units])
        difference = rounded_cents(sum(row[units] for row in bills)) - sum(row[cents] for row in bills)
        if difference:
            sign = 1 if difference > 0 else -1
            ordered = sorted(bills, key=lambda row: (
                -sign * (row[units] - 100 * row[cents]),
                str(row.get('campaign_id') or ''), str(row.get('campaign') or '')))
            for row in ordered[:abs(difference)]:
                row[cents] += sign
    return bills


def merge_settled(insights, bills, keys, metric_defaults):
    """Use the two bill event types exactly once, including bill-only identities.

    The insight feed is useful intraday. After IAA arrives the insight money may
    be repopulated by the supplier, so replace its revenue for this source/day.
    """
    if not any(row["ad_events"] for row in bills):
        return insights, False
    def identity(row):
        return tuple(str(row.get(key) or "") for key in keys)
    rows = {identity(row): dict(row, revenue_cents=0, iaa_cents=0) for row in insights}
    for bill in bills:
        key = identity(bill)
        if key not in rows:
            rows[key] = dict(metric_defaults, **{field: bill.get(field) for field in keys})
            rows[key].update(date=bill["date"], site_id=bill["site_id"])
            if "platform" in bill:
                rows[key]["platform"] = bill["platform"]
        row = rows[key]
        row["revenue_cents"] += bill["iap_cents"] + bill["iaa_cents"]
        row["iaa_cents"] = row.get("iaa_cents", 0) + bill["iaa_cents"]
        row["updated_at"] = max(str(row.get("updated_at") or ""), str(bill.get("updated_at") or ""))
    return list(rows.values()), True
