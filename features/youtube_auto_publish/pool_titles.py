"""Display-only English titles for one page of the YouTube global queue."""
from collections import defaultdict
from contextlib import closing
import json
import logging
import re

from .cache import ReadCache
from .templates import WorkflowError


def warehouse_titles(ids):
    """The social report's English-title projection covers DramaWave only."""
    from features.social_analytics.warehouse_reader import DEFAULT_ROOT, connect, current
    _, path = current(DEFAULT_ROOT)
    sql = 'SELECT content_id,payload FROM titles WHERE content_id IN (%s)' % ','.join('?' for _ in ids)
    result = {}
    with closing(connect(path)) as db:
        for cid, payload in db.execute(sql, ids):
            row = json.loads(payload)
            name = row.get('drama_english_name')
            if row.get('drama_english_status') == 'matched' and name:
                result[('1479', cid)] = (name, 'matched')
    return result


def catalog_titles(query, keys):
    # Use the product's series code to find its English version. Localized
    # releases of the same drama can have different content IDs.
    groups = defaultdict(list)
    for app, cid in keys:
        groups[app].append('CONVERT(0x%s USING utf8mb4) COLLATE utf8mb4_unicode_ci' % cid.encode().hex())
    where = ' OR '.join('(s.app_id=%s AND s.content_id IN (%s))' % (app, ','.join(ids))
                        for app, ids in groups.items())
    sql = f"""SELECT DISTINCT HEX(JSON_ARRAY(s.app_id,s.content_id,s.series_code,TRIM(e.name)))
              FROM kunlunads_dev.ads_drama_info s LEFT JOIN kunlunads_dev.ads_drama_info e
                ON e.app_id=s.app_id AND e.series_code=s.series_code
                AND BINARY e.series_code=BINARY s.series_code AND e.language='en'
              WHERE ({where}) AND s.series_code<>'' AND s.series_code<>'0' LIMIT 1001"""
    rows = query(sql)
    if len(rows) > 1000:
        raise ValueError('title_lookup_limit')
    codes, names = defaultdict(set), defaultdict(set)
    for row in rows:
        app, cid, code, name = json.loads(bytes.fromhex(row[0]))
        key = (str(app), cid)
        if key in keys and code:
            codes[key].add(code)
            if name and name.strip():
                names[key].add(name.strip())
    result = {}
    for key in keys:
        if len(codes[key]) > 1 or len(names[key]) > 1:
            result[key] = ('', 'ambiguous')
        elif names[key]:
            result[key] = (next(iter(names[key])), 'matched')
        else:
            result[key] = ('', 'missing')
    return result


class PoolTitles:
    def __init__(self, source):
        self.source = source
        self.cache = ReadCache(workers=1)

    def enrich(self, items):
        keys = {(r['app_id'], r['content_id']) for r in items
                if re.fullmatch(r'[1-9][0-9]{0,18}', r['app_id']) and 0 < len(r['content_id']) <= 256}
        values = {}
        ids = [cid for app, cid in keys if app == '1479']
        query = getattr(self.source, 'query_runner', None)
        if ids and query:
            try:
                values = warehouse_titles(ids)
            except Exception as exc:
                logging.warning('YouTube pool title snapshot unavailable: %s', type(exc).__name__)
        missing = tuple(sorted(keys - values.keys()))
        # The queue and its controls remain available while a cache miss is
        # resolved by the existing gated, read-only material query runner.
        pending = False
        if missing and query:
            try:
                extra, status = self.cache.read(missing, lambda: catalog_titles(query, missing))
                values.update(extra)
                pending = status['refreshing'] and not extra
            except WorkflowError:
                pass
        for row in items:
            key = (row['app_id'], row['content_id'])
            fallback = 'missing' if key not in keys else 'loading' if pending else 'unavailable'
            row['english_title'], row['english_title_status'] = values.get(key, ('', fallback))
