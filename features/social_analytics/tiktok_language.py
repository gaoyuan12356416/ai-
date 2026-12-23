"""Language evidence for unowned site 2250 effects. Never infer a publisher."""
from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime
from pathlib import Path
import re
import sqlite3

from .bill_income import rounded_cents, window
from .warehouse_schema import fact_key, METRICS

EVENTS = Path('/mnt/data-disk/tt-landing-analytics/events.sqlite3')
# First date the TT bridge emitted verifiable outbound labels.
FIRST_MARKERS = '2026-12-15'
LANGUAGE = re.compile(r'[a-z]{2,3}(?:-[A-Za-z0-9]{2,8})?')
# The fixed field precedes the title, which the upstream feed can truncate.
CAMPAIGN = re.compile(r'yingliang_post_CLV_VL_[A-Za-z0-9._]+\*[0-9]{10}none(' + LANGUAGE.pattern + r')\*')
LABEL = re.compile(r'-tl[12]-([0-9a-f]{24})')
FIELDS = METRICS + ('iaa_cents',)


def drama_languages(reader, ids, titles=None):
    """Exact DramaWave content, never the locale of the viewer or the series."""
    values = defaultdict(set)
    names = defaultdict(set)
    ids = sorted(set(ids))
    for offset in range(0, len(ids), 300):
        batch = ids[offset:offset + 300]
        items = ','.join('0x' + key.encode('utf-8').hex() for key in batch)
        sql = ("SELECT DISTINCT HEX(JSON_OBJECT('id',content_id,'language',language,'title',name)) "
               "FROM kunlunads_dev.ads_drama_info WHERE app_id=1479 AND content_id IN (" + items + ")")
        for row in reader.query([sql]):
            if row['id'] in batch:
                values[row['id']].add(row['language'] or '')
                if titles is not None and row.get('title'):
                    names[row['id']].add(row['title'])
    if titles is not None:
        titles.update({key: next(iter(labels)) for key, labels in names.items() if len(labels) == 1})
    return {key: next(iter(langs)) for key, langs in values.items()
            if len(langs) == 1 and LANGUAGE.fullmatch(next(iter(langs)))}


def legacy_sql(day, provisional):
    lo, hi = window(day)
    table = 'ads_drama_bills_t0' if provisional else 'ads_drama_bills'
    # Only a one-way payer key is needed in memory to count a repeat payer once.
    return f"""SELECT HEX(JSON_OBJECT('day','{day}','t0',{int(provisional)},
        'campaign',COALESCE(campaign,''),'event',event_name,'source',af_channel,
        'label',adset,'installed',install_time,'ts',event_time,
        'payer',IF(event_name='af_purchase' AND COALESCE(user_id,'') NOT IN ('','0'),
                   SHA2(CAST(user_id AS CHAR),256),NULL),
        'units',CAST(ROUND(COALESCE(event_revenue_usd,0)*10000) AS SIGNED)))
        FROM kunlunads_dev.{table} FORCE INDEX(idx_site_event_time)
        WHERE site_id='2250' AND event_time>={lo} AND event_time<{hi}
        AND BINARY campaign_id='0001' AND event_name IN ('install','af_purchase','ad_revenue')"""


def outbound_events(receipts, path):
    tokens = sorted({match[1] for row in receipts if (match := LABEL.fullmatch(row['label'] or ''))})
    result = {}
    if not tokens:
        return result
    with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=4)) as db:
        for offset in range(0, len(tokens), 400):
            batch = tokens[offset:offset + 400]
            sql = """SELECT o.token,e.content,e.source,e.stamp FROM tt_outbound o
                     JOIN event e USING(file_key,offset) WHERE e.mode='generic_fallback'
                     AND e.kind IN ('continue','featured_open') AND e.content<>''
                     AND o.token IN (""" + ','.join('?' * len(batch)) + ')'
            for token, content, channel, stamp in db.execute(sql, batch):
                result[token] = content, channel, int(datetime.fromisoformat(stamp.replace('Z', '+00:00')).timestamp())
    return result


def receipt_language(row, exits, languages):
    match = LABEL.fullmatch(row['label'] or '')
    event = exits.get(match[1]) if match else None
    if not event or not row['installed'] or event[2] > row['installed']:
        return ''
    if row['source'] not in (None, '', event[1]):
        return ''
    # Ad revenue is dated at UTC midnight, even for a same-day installation.
    if row['ts'] < (row['installed'] // 86400 * 86400 if row['event'] == 'ad_revenue' else row['installed']):
        return ''
    return languages.get(event[0], '')


def reconciled_cents(units, target):
    # Keep the existing daily site -> campaign allocation. Apply any subcent
    # remainder within that exact bucket, including its unlabelled receipts.
    if not units or abs(rounded_cents(sum(units.values())) - target) > 1:
        return {'': target}
    amounts = {lang: rounded_cents(value) for lang, value in units.items()}
    delta = target - sum(amounts.values())
    if delta:
        sign = 1 if delta > 0 else -1
        order = sorted(units, key=lambda lang: (-sign * (units[lang] - 100 * amounts[lang]), lang))
        for lang in order[:abs(delta)]:
            amounts[lang] += sign
    return amounts


def split_legacy(metric, receipts):
    """Match each metric independently to its original UTC-day campaign total."""
    parts = defaultdict(Counter)
    installs, payers, iap, iaa = Counter(), defaultdict(set), Counter(), Counter()
    for row in receipts:
        lang = row['language']
        if row['event'] == 'install':
            installs[lang] += 1
        elif row['event'] == 'af_purchase':
            payers[row['payer']].add(lang)
            iap[lang] += row['units']
        elif row['event'] == 'ad_revenue':
            iaa[lang] += row['units']
    if sum(installs.values()) == metric['installs']:
        for lang, count in installs.items():
            parts[lang]['installs'] += count
    if None not in payers and len(payers) == metric['conversions']:
        for langs in payers.values():
            parts[next(iter(langs)) if len(langs) == 1 else '']['conversions'] += 1
    ad = metric.get('iaa_cents', 0)
    for lang, cents in reconciled_cents(iap, metric['revenue_cents'] - ad).items():
        parts[lang]['revenue_cents'] += cents
    for lang, cents in reconciled_cents(iaa, ad).items():
        parts[lang]['iaa_cents'] += cents
        parts[lang]['revenue_cents'] += cents
    # Clicks and views in the legacy insight have no outbound token. Do not
    # substitute bridge visits, or distribute them in proportion to installs.
    for field in FIELDS:
        parts[''][field] += metric.get(field, 0) - sum(p[field] for p in parts.values())
    return {lang: {k: v for k, v in part.items() if v} for lang, part in parts.items() if any(part.values())}


def legacy_parts(reader, rows, path):
    days = sorted({row['date'] for row in rows})
    sql = [legacy_sql(day, provisional) for day in days for provisional in (False, True)]
    receipts = reader.query(sql)
    final = {(r['day'], r['event']) for r in receipts if not r['t0']}
    receipts = [r for r in receipts if not r['t0'] or (r['day'], r['event']) not in final]
    exits = outbound_events(receipts, path)
    languages = drama_languages(reader, [value[0] for value in exits.values()])
    groups = defaultdict(list)
    for receipt in receipts:
        receipt['language'] = receipt_language(receipt, exits, languages)
        groups[receipt['day'], receipt['campaign']].append(receipt)
    for row in rows:
        yield row, split_legacy(row, groups[row['date'], row.get('campaign') or ''])


def enrich_languages(data, reader, baseline=None, path=EVENTS):
    """Backfill only changed TT payloads. Keep older verified effects intact."""
    candidates = {row['key'][0] for row in data['catalog'] if row['platform'] == 'tiktok'}
    languages, legacy, landing = set(), defaultdict(list), []
    changed = 0

    def save(row, parts):
        nonlocal changed
        if any(sum(p.get(k, 0) for p in parts.values()) != row.get(k, 0) for k in FIELDS):
            raise ValueError('tiktok_language_sum_mismatch')
        row['tiktok_language_parts'] = parts if any(parts) else {}
        languages.update(k for k in parts if k)
        if baseline is not None and row['date'] < baseline.cut:
            baseline.revised_tiktok.add(fact_key(row))
        changed += 1

    def single(row, language):
        if language:
            save(row, {language: {k: row[k] for k in FIELDS if row.get(k)}})

    for row in data['metrics']:
        if row['platform'] != 'tiktok' or not row.get('tiktok_unassigned'):
            continue
        if 'tiktok_language_parts' in row:
            languages.update(k for k in row['tiktok_language_parts'] if k)
        elif row['campaign_id'] in candidates:
            continue  # Already covered by the frozen publication rules, including conflicts.
        elif row.get('tiktok_landing_drama'):
            landing.append(row)
        elif row.get('tiktok_source_kind') == 'generic':
            if row['date'] >= FIRST_MARKERS and any(row.get(k) for k in ('installs','conversions','revenue_cents','iaa_cents')):
                legacy[row['date']].append(row)
        else:
            match = CAMPAIGN.match(row.get('campaign') or '')
            if match:
                single(row, match[1])
    if landing:
        try:
            titles = {}
            resolved = drama_languages(reader, [row['tiktok_landing_drama'] for row in landing], titles)
            for row in landing:
                content = row['tiktok_landing_drama']
                if content in resolved:
                    row['tiktok_landing_title'] = titles.get(content, content)
                    single(row, resolved[content])
        except Exception as exc:
            print('tiktok_landing_language_partial', type(exc).__name__, flush=True)
    days = sorted(legacy)
    for start in range(0, len(days), 7):
        batch = [r for day in days[start:start + 7] for r in legacy[day]]
        try:
            for row, parts in legacy_parts(reader, batch, path):
                save(row, parts)
        except Exception as exc:
            print('tiktok_legacy_language_partial', days[start], type(exc).__name__, flush=True)
    print('tiktok_effect_languages', len(languages), 'enriched', changed, flush=True)
    return sorted(languages)
