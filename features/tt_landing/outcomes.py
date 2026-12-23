"""Refresh UTC site 2250 bills and exit cohorts. No database queries on the web path."""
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
from .experiment import IN_EXPERIMENT, ORIGIN, boundaries

TAGGED_SINCE = '2026-12-15T09:37:40Z'
FIRST_DAY = date.fromisoformat(TAGGED_SINCE[:10])
TAG = re.compile(r'-tl1-([0-9a-f]{24})\Z')
EVENTS = ('install', 'af_purchase', 'ad_revenue')
SNAPSHOT = 'outcomes.json'


def stamp(seconds):
    return datetime.fromtimestamp(seconds, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def statement(day, provisional):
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
        WHERE site_id='2250' AND event_time>={start} AND event_time<{stop}
        AND event_name IN ('install','af_purchase','ad_revenue')"""


def read_day(reader, day):
    rows = reader.query([statement(day, False), statement(day, True)], timeout=65)
    by_event = defaultdict(list)
    first, stop = window(day)
    from features import public_link_ids as public_ids
    for item in public_ids.outcome_records(rows,'2250',day):
        event = item['event']
        if event not in EVENTS or not first <= item['ts'] < stop or item['t0'] not in (0, 1):
            raise ValueError('TT bill date or source mismatch')
        by_event[event, item['t0']].append(item)
    # Keep only event-day sums for the whole site. A receipt without an exit
    # marker still belongs to the channel, never to a particular visit.
    site = dict(installs=None, orders=0, iap=0, iaa=None, provisional=False)
    data = dict(through=0, settled=[], facts=[], site_day=site)
    for event in EVENTS:
        # Pick one feed per event and UTC day. Never add provisional receipts to
        # their final copy. Each source enforces a unique order_id.
        final = by_event[event, 0]
        if final:
            data['settled'].append(event)
        receipts = final or by_event[event, 1]
        if not receipts:
            continue
        if not final:
            site['provisional'] = True
        if event == 'install':
            site['installs'] = len(receipts)
        else:
            if any(r['units'] is None for r in receipts):
                raise ValueError('Missing TT revenue amount')
            units = sum(int(r['units']) for r in receipts)
            if event == 'af_purchase':
                site.update(orders=len(receipts), iap=units)
            else:
                site['iaa'] = units
        for row in receipts:
            if event == 'install':
                data['through'] = max(data['through'], row['ts'])
            if not row['identity'] or not row['installed']:
                continue
            marker = re.fullmatch(r'-tl2-([0-9a-f]{24})',row['label'] or '') if row['channel']==public_ids.MARKER else TAG.fullmatch(row['label'] or '')
            if not marker and event == 'install':
                continue
            data['facts'].append([row['identity'], event, marker[1] if marker else '',
                                  campaign_key(row['cid'], row['name']), row['channel'] or '',
                                  int(row['installed']), int(row['ts']), int(row['units'] or 0)])
    if not rows:
        data['site_day'] = None
    return data


def exit_index(path):
    with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro', uri=True, timeout=10)) as db:
        db.row_factory = sqlite3.Row
        # The log's origin assignment owns the arm. Neither URL parameters nor
        # the ad-set label identify an arm, an owner or a tenant.
        return {r['token']: dict(r) for r in db.execute(f"""
            SELECT x.token,e.stamp,e.mode,e.route_key,e.source,p.stamp AS opened_at,a.arm FROM tt_outbound x
            JOIN event e USING(file_key,offset) {ORIGIN}
            WHERE {IN_EXPERIMENT} AND p.result='成功'
              AND e.kind IN ('continue','featured_open')""", boundaries(db))}


def attribute(days, exits):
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
        if channel not in ('!public-v2', 'TT' if mode == 'code_exact' else event['source']):
            continue
        if mode == 'code_exact' and route != event['route_key']:
            continue
        if mode == 'generic_fallback' and route != campaign_key('0001', 'TTpost'):
            continue
        verified[user] = token, route
        totals[token]['activations'] += 1
        if event.get('arm') in ('clip1_a','clip1_b'):
            opened = datetime.fromisoformat(event['opened_at'].replace('Z','+00:00')).timestamp()
            if opened <= installed < opened + 86400:
                totals[token]['activated_24h'] = 1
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


def refresh(reader, root, today):
    # Re-read the open days for late arrivals. Cold days are stored only on the
    # data disk, private to the job. Missing settlements remain eligible for retry.
    folder = root / 'outcome-days'
    folder.mkdir(mode=0o700, exist_ok=True)
    days = {}
    installs = set()
    with closing(sqlite3.connect((root / DB.name).resolve().as_uri()+'?mode=ro', uri=True)) as db:
        first = boundaries(db)['first']
    if not first:
        raise ValueError('TT experiment has no start time')
    d = date.fromisoformat(first[:10])
    while d <= today:
        day = d.isoformat()
        path = folder / (day + '.json')
        cached = json.loads(path.read_text()) if path.exists() else None
        if (not cached or 'site_day' not in cached or d >= today - timedelta(days=2) or
                ('ad_revenue' not in cached['settled'] and d >= today - timedelta(days=7))):
            fresh = read_day(reader, day)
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
    totals = attribute(days, exits)
    payload = dict(since=TAGGED_SINCE, experiment_start=first, refreshed=utc_now(), through=stamp(through),
                   iaa_day=max((k for k,v in days.items() if 'ad_revenue' in v['settled']), default=None),
                   covered=[k for k,v in days.items() if v['through']], totals=totals,
                   site_days={k:v['site_day'] for k,v in days.items() if v['site_day']})
    atomic_json(root / SNAPSHOT, payload)
    return dict(refreshed=payload['refreshed'], through=payload['through'], iaa_day=payload['iaa_day'],
                destinations=len(exits), matched=len(totals),
                activations=sum(v['activations'] for v in totals.values()))


if __name__ == '__main__':
    print(json.dumps(refresh(Reader(os.environ), ROOT, datetime.now(timezone.utc).date())))
