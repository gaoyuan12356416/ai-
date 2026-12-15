"""Discover Mobo language editions ahead of release, then check only those editions."""
from dataclasses import dataclass
import re
from typing import Optional

from features.drama_launch_window import normalize
from features.hit_drama_target import target_language
from features.moboreels_hit import institution_id, LANGUAGES, MOBO_PRODUCTS
from features import moboreels_launch_time as launch


POLICY = 'mobo_upcoming_v1'
_BATCH = 250


def applies(window):
    if not isinstance(window, str):
        return False
    try:
        value = normalize(window)
        return isinstance(value, str) and int(value.split('~')[0]) < 0
    except ValueError:
        return False


def language_key(value):
    try:
        lang = target_language(value)
    except (TypeError, ValueError):
        return ''
    return {'zh-tw': 'zh-hant', 'tl': 'fil'}.get(lang, lang)


def _table(schema, name):
    if not re.fullmatch(r'[A-Za-z0-9_]+', schema):
        raise ValueError('invalid Mobo catalog schema')
    return f'`{schema}`.{name}'


def _chunks(items):
    for offset in range(0, len(items), _BATCH):
        yield items[offset:offset + _BATCH]


def _catalog():
    return """SELECT d.story_id,d.lang_id,d.is_show,d.story_name,d.source_publish_time
                FROM ads_ai.cdreader_koc_drama d
               WHERE d.institution_user_id=%s AND d.project_type=2"""


def _language(row):
    return language_key('pl' if row.get('lang_id') == 23 else LANGUAGES.get(row.get('lang_id')))


def _note_materials(select, schema, stories, config, now):
    # These are early availability hints, never material reservations. Read
    # current media, duration, eligibility and history again at final selection.
    from features.material_products import selected
    products = [p for p in selected(config) if p.casefold() in MOBO_PRODUCTS]
    if not products:
        return
    for story in stories.values():
        story['source_material_count'] = 0
    rule = config.get('material_rule', {})
    predicates = []
    filter_params = []
    for key, op in [('duration_min_seconds', '>='), ('duration_max_seconds', '<=')]:
        if rule.get(key) is not None:
            predicates.append('s.video_duration' + op + '%s')
            filter_params.append(rule[key])
    table = _table(schema, 'ads_custom_source')
    filters = ''.join(' AND ' + field for field in predicates)
    if rule.get('upload_time'):
        from features import material_upload_time
        sql, params = material_upload_time.predicate(material_upload_time.bounds(rule['upload_time'], now))
        filters += sql
        filter_params.extend(params)
    product_slots = ','.join(['%s'] * len(products))
    for ids in _chunks(list(stories)):
        marks = ','.join(['%s'] * len(ids))
        sql = f"""SELECT s.data_source_id content_id, LOWER(TRIM(s.language)) lang,
                         COUNT(*) n, MIN(s.id) example_id
                    FROM {table} s FORCE INDEX(idx_source_type_source_id)
                   WHERE s.data_source=%s AND s.data_source_id IN ({marks})
                     AND s.product IN ({product_slots}) AND s.type=2 AND s.is_delete=0
                     AND s.url<>'' {filters}
                   GROUP BY s.data_source_id,LOWER(TRIM(s.language))"""
        params = (int(config.get('material_data_source', 6)), *ids, *products, *filter_params)
        for row in select(sql, params):
            story = stories.get(str(row['content_id']))
            if story and language_key(row['lang']) == story['language']:
                story['source_material_count'] = story.get('source_material_count', 0) + int(row['n'])
                story['example_material_id'] = str(row['example_id'])


def discover(select, schema, window, now_epoch, *, material_config=None):
    now = int(now_epoch)
    if not applies(window):
        raise ValueError('Moboreels 预扫仅适用于含未来天数的模板')
    time_sql, time_params = launch.window_sql(window, now)
    sql = _catalog() + time_sql
    stories = {}
    for row in select(sql, (institution_id(), *time_params)):
        story_id = str(row['story_id'] or '').strip()
        at = launch.parse(row.get('source_publish_time'))
        if not story_id or not launch.matches(row.get('source_publish_time'), window, now):
            continue
        # A not-yet-listed provider row may not have its language metadata yet.
        # Keep the identity and resolve only from that provider row on recheck.
        stories[story_id] = {'language': _language(row), 'at': at,
                             'scheduled': row['is_show'] != 1}
    plan = {'policy': POLICY, 'scanned_at': now, 'stories': stories,
            'time_source': launch.TIME_SOURCE, 'time_zone': 'Asia/Shanghai'}
    if material_config is not None and stories:
        try:
            _note_materials(select, schema, stories, material_config, now)
        except Exception as exc:
            # A material hint is advisory. A failed hint must not discard the
            # schedule snapshot or prevent independent profiles from proceeding.
            import logging
            plan['material_scan'] = 'unavailable'
            logging.getLogger(__name__).warning('mobo.upcoming.material_hints %s', type(exc).__name__)
            for story in stories.values():
                story.pop('source_material_count', None)
                story.pop('example_material_id', None)
    return plan


@dataclass
class Availability:
    ready: dict
    pending: dict
    retry_at: Optional[int]


def assess(select, schema, plan, language, now_epoch):
    """Consult current times and provider visibility, retaining frozen story identities."""
    if plan.get('policy') != POLICY:
        raise ValueError('Moboreels 预扫计划版本无效')
    lang = language_key(language)
    frozen = plan['stories']
    ids = [sid for sid, data in frozen.items() if lang and data.get('language', '') in ('', lang)]
    now = int(now_epoch)
    ready, pending = {}, {}
    next_hour = (now // 3600 + 1) * 3600
    near_retry = now + 300
    if ids:
        institution = institution_id()
    for chunk in _chunks(ids):
        sql = _catalog() + ' AND d.story_id IN (' + ','.join(['%s'] * len(chunk)) + ')'
        for row in select(sql, (institution, *chunk)):
            sid = str(row['story_id'])
            original = frozen.get(sid)
            provider_language = _language(row)
            if not original or (provider_language and provider_language != lang):
                continue
            # This also revalidates legacy waiting plans without trusting their
            # old package-derived time. Already-reserved tasks bypass reselect.
            at = launch.parse(row.get('source_publish_time'))
            if not at:
                continue
            if at > now:
                pending[sid] = min(at, next_hour)
                continue
            if row['is_show'] != 1:
                if original.get('scheduled') or not provider_language:
                    pending[sid] = near_retry
                continue
            if provider_language == lang:
                ready[sid] = {'name': str(row['story_name'] or ''), 'at': at}
    wakeups = list(pending.values())
    if ready:
        wakeups.append(near_retry)  # a same-language source video may arrive after listing
    return Availability(ready, pending, min(wakeups, default=None))
