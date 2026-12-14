"""Display-only DramaWave titles, independent of revenue and publication identity."""
from collections import defaultdict
import json
import re

from features.socialkit_analytics.collector import GatedReader
from features.youtube_analytics.titles import literal
from .collector import APP_ID


def _read(reader, values, projection, condition):
    """Read indexed batches in one bounded, gated transaction per lookup stage."""
    keys = sorted(values)
    statements = []
    for start in range(0, len(keys), 100):
        batch = ','.join(map(literal, keys[start:start + 100]))
        statements.append(
            f"SELECT DISTINCT HEX(JSON_OBJECT('batch',{start},{projection})) FROM kunlunads_dev.ads_drama_info "
            f"WHERE app_id={APP_ID} AND {condition} IN ({batch}) LIMIT 1001")
    if statements:
        counts = defaultdict(int)
        for row in reader.records(statements):
            counts[row['batch']] += 1
            if counts[row['batch']] > 1000:
                raise ValueError('english_title_limit')
            yield row


def english_titles(reader, ids):
    series, names = defaultdict(set), defaultdict(set)
    for row in _read(reader, ids, "'id',content_id,'code',series_code", "content_id"):
        code = str(row.get('code') or '').strip()
        if row['id'] in ids and code and code != '0':
            series[row['id']].add(code)
    codes = {next(iter(s)) for s in series.values() if len(s) == 1}
    for row in _read(reader, codes, "'code',series_code,'name',TRIM(name)", "language='en' AND series_code"):
        code = str(row.get('code') or '').strip()
        # Original and dubbed editions can share the same official English title.
        name = re.sub(r'\s*\(Dubbed\)\s*$', '', row.get('name') or '', flags=re.I).strip()
        if code in codes and name:
            names[code].add(name)
    result = {}
    for content_id in ids:
        options = series[content_id]
        choices = names[next(iter(options))] if len(options) == 1 else set()
        state = ('ambiguous' if len(options) > 1 or len(choices) > 1 else
                 'matched' if choices else 'missing')
        result[content_id] = dict(drama_english_name=next(iter(choices)) if state == 'matched' else '',
                                  drama_english_status=state)
    return result


def add_english_titles(report, app):
    # The warehouse only has titles for our own catalog. Resolve SocialKit-only IDs too.
    events = report['events']
    ids = {row['drama'] for row in events}
    if not ids:
        return
    try:
        titles = english_titles(GatedReader(app, timeout=45, statement_ms=8000), ids)
    except Exception as exc:
        print(json.dumps(dict(event='gap_english_titles_unavailable', error=type(exc).__name__)), flush=True)
        titles = {}
    for row in events:
        row.update(titles.get(row['drama'], dict(drama_english_name='', drama_english_status='unavailable')))
