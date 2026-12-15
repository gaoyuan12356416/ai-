"""Refresh TT landing cohorts from site 2250. No database queries on the web path."""
from collections import Counter, defaultdict
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
import json
import os
import re
import sqlite3

from features.social_analytics.bill_income import window
from features.social_analytics.tiktok import campaign_key
from features.social_analytics.warehouse_refresh import Reader, atomic_json
from .collect import DB, ROOT, utc_now

TAGGED_SINCE = '2026-12-15T09:37:40Z'
FIRST_DAY = date.fromisoformat(TAGGED_SINCE[:10])
TAG = re.compile(r'-tl1-([0-9a-f]{24})\Z')
EVENTS = ('install', 'af_purchase', 'ad_revenue')
SNAPSHOT = 'outcomes.json'


def stamp(seconds):
    return datetime.fromtimestamp(seconds, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def statement(day, provisional, site='2250'):
    if site not in ('2250','2284'):
        raise ValueError('Invalid site')
    start, stop = window(day)
    table = 'ads_drama_bills_t0' if provisional else 'ads_drama_bills'
    # The application identifier and the exact install second disambiguate repeat
    # installs. Only a digest leaves MySQL. The site/time index bounds each read.
    return f"""SELECT HEX(JSON_OBJECT('t0',{int(provisional)},'event',event_name,
        'ts',event_time,'installed',install_time,'label',RIGHT(adset,29),
        'identity',IF(COALESCE(appsflyer_id,'')='' OR COALESCE(app_id,'')='',NULL,
                      SHA2(JSON_ARRAY(app_id,appsflyer_id,install_time),256)),
        'channel',af_channel,'cid',campaign_id,'name',campaign,
        'units',CAST(ROUND(event_revenue_usd*10000) AS SIGNED)))
        FROM kunlunads_dev.{table} FORCE INDEX(idx_site_event_time)
        WHERE site_id='{site}' AND event_time>={start} AND event_time<{stop}
        AND event_name IN ('install','af_purchase','ad_revenue')"""


def read_day(reader, day, *, site='2250', tag=TAG, identity_key=campaign_key):
    rows = reader.query([statement(day, False, site), statement(day, True, site)], timeout=65)
    by_event = defaultdict(list)
    first, stop = window(day)
    for item in rows:
        event = item['event']
        if event not in EVENTS or not first <= item['ts'] < stop or item['t0'] not in (0, 1):
            raise ValueError('TT bill date or source mismatch')
        by_event[event, item['t0']].append(item)
    data = dict(through=0, settled=[], facts=[])
    for event in EVENTS:
        # Pick one feed per event and UTC day. Never add provisional receipts to
        # their final copy. Each source enforces a unique order_id.
        final = by_event[event, 0]
        if final:
            data['settled'].append(event)
        for row in final or by_event[event, 1]:
            if event == 'install':
                data['through'] = max(data['through'], row['ts'])
            if not row['identity'] or not row['installed']:
                continue
            marker = tag.fullmatch(row['label'] or '')
            if not marker and event == 'install':
                continue
            if event != 'install' and row['units'] is None:
                raise ValueError('Missing TT revenue amount')
            data['facts'].append([row['identity'], event, marker[1] if marker else '',
                                  identity_key(row['cid'], row['name']), row['channel'] or '',
                                  int(row['installed']), int(row['ts']), int(row['units'] or 0)])
    return data


def exit_index(path):
    with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro', uri=True, timeout=10)) as db:
        db.row_factory = sqlite3.Row
        # The log's origin assignment owns the arm. Neither URL parameters nor
        # the ad-set label identify an arm, an owner or a tenant.
        return {r['token']: dict(r) for r in db.execute("""
            SELECT x.token,e.stamp,e.mode,e.route_key,e.source,e.code FROM tt_outbound x
            JOIN event e USING(file_key,offset) JOIN tt_visit v USING(file_key,offset)
            JOIN tt_visit a ON a.visit=v.visit AND a.arm IN ('abc_a','abc_b','abc_c')
            JOIN event p ON p.file_key=a.file_key AND p.offset=a.offset
            WHERE p.kind='page' AND p.result='成功' AND p.stamp<=e.stamp
              AND p.traffic<>'机器人或工具' AND e.traffic<>'机器人或工具'
              AND e.kind IN ('continue','featured_open')""")}


def attribute(days, exits, *, match=None):
    identities = defaultdict(set)
    money = []
    for day in days.values():
        for user, event, token, route, channel, installed, ts, units in day['facts']:
            if event == 'install':
                identities[user].add((token, route, channel, installed))
            else:
                money.append((user, event, token, route, installed, ts, units))
    verified = {}
    totals = defaultdict(Counter)
    for user, candidates in identities.items():
        if len(candidates) != 1:
            continue
        token, route, channel, installed = next(iter(candidates))
        event = exits.get(token)
        if not event or event['stamp'] > stamp(installed):
            continue
        mode = event['mode']
        if match is not None:
            if not match(event,route,channel):
                continue
        elif channel != ('TT' if mode == 'code_exact' else event['source']):
            continue
        if mode == 'code_exact' and route != event['route_key']:
            continue
        if match is None and mode == 'generic_fallback' and route != campaign_key('0001', 'TTpost'):
            continue
        verified[user] = token, route
        totals[token]['activations'] += 1
    for user, event, marker, route, installed, ts, units in money:
        token, key = verified.get(user, ('',''))
        if not token or route != key or (marker and marker != token):
            continue
        # IAA bills are stamped at 00:00 UTC even on the day of installation.
        earliest = installed // 86400 * 86400 if event == 'ad_revenue' else installed
        if ts < earliest:
            continue
        if event == 'af_purchase':
            totals[token]['orders'] += 1
            totals[token]['iap'] += units
        else:
            totals[token]['iaa'] += units
    return dict(totals)


def refresh(reader, root, today, *, since=TAGGED_SINCE, day_reader=read_day, match=None):
    # Re-read the open days for late arrivals. Cold days are stored only on the
    # data disk, private to the job. Missing settlements remain eligible for retry.
    folder = root / 'outcome-days'
    folder.mkdir(mode=0o700, exist_ok=True)
    days = {}
    installs = set()
    d = date.fromisoformat(since[:10])
    while d <= today:
        day = d.isoformat()
        path = folder / (day + '.json')
        cached = json.loads(path.read_text()) if path.exists() else None
        if (not cached or d >= today - timedelta(days=2) or
                ('ad_revenue' not in cached['settled'] and d >= today - timedelta(days=7))):
            fresh = day_reader(reader, day)
            if cached and cached['through'] and not fresh['through']:
                raise ValueError('TT install data temporarily unavailable')
            # Keep no revenue ledger for other site traffic. Receipts that
            # precede a late installation are reconsidered on the next refresh.
            installs.update(row[0] for row in fresh['facts'] if row[1] == 'install')
            fresh['facts'] = [row for row in fresh['facts'] if row[0] in installs]
            atomic_json(path, fresh)
            cached = fresh
        else:
            installs.update(row[0] for row in cached['facts'] if row[1] == 'install')
        days[day] = cached
        d += timedelta(days=1)
    through = max((v['through'] for v in days.values()), default=0)
    if not through:
        raise ValueError('No TT installation coverage')
    exits = exit_index(root / DB.name)
    totals = attribute(days, exits, match=match)
    payload = dict(since=since, refreshed=utc_now(), through=stamp(through),
                   iaa_day=max((k for k,v in days.items() if 'ad_revenue' in v['settled']), default=None),
                   covered=[k for k,v in days.items() if v['through']], totals=totals)
    atomic_json(root / SNAPSHOT, payload)
    return dict(refreshed=payload['refreshed'], through=payload['through'], iaa_day=payload['iaa_day'],
                destinations=len(exits), matched=len(totals),
                activations=sum(v['activations'] for v in totals.values()))


if __name__ == '__main__':
    print(json.dumps(refresh(Reader(os.environ), ROOT, datetime.now(timezone.utc).date())))
