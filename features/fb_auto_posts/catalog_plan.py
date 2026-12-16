"""Read one complete, multi-language index for an unrestricted FB template run.

The index holds material IDs. Only ranked candidates need their URL and copy.
An invalid or concurrently removed winner is excluded and the same ranking is
refilled before the planner receives any Page snapshot.
"""
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta, timezone
from heapq import nsmallest
from itertools import islice
import time
from contextlib import ExitStack
import re

from features.material_products import contains as has_product, selected
from features.fb_video_publish.moboreels import contains as mobo
from features.fb_video_publish.runtime_source import BrokerReadOnlyMySQL
from features.fb_video_publish.templates import TemplateError
from features.x_tag_revenue.core import language as profile_language
from .languages import page_language
from .drama_limit import PagePercentiles, shared_limit
from .metrics import MetricTotals
from .repositories import CandidateSnapshot, MaterialCandidate, MaterialRepository, RepositoryError
from .repositories import _decimal, _description, _https


# The existing broker permits REPLACE on its approved tables. Escape XML 1.0
# control characters only when a raw read fails, without changing source text.
XML_ESCAPES = {'~~':'~', **{f'~{i:02x}':chr(i) for i in range(32) if i not in (9,10,13)},
               '~fe':'\ufffe','~ff':'\uffff'}
XML_ESCAPE_PATTERN = re.compile('|'.join(re.escape(token) for token in XML_ESCAPES))


def supports(config, materials):
    return (isinstance(materials, MaterialRepository) and config.get('drama_launch_window_days') == 0
            and not config.get('hit_drama_publish') and not mobo(config.get('message_template'))
            and (has_product(config, 'DramawaveSource') or config.get('_profile_selection')))


def placeholders(items):
    return ','.join('%s' for _ in items)


def batches(items, size):
    for offset in range(0, len(items), size):
        yield items[offset:offset + size]


def rank(totals, rule):
    value = getattr(totals, rule['sort_by'])
    return (value is None, 0 if value is None else (-value if rule['sort_direction'] == 'desc' else value))


def matches(totals, rule):
    return all(MaterialRepository._in_range(getattr(totals, key), rule[key + '_min'], rule[key + '_max'])
               for key in ('spend', 'roas'))


class Catalog:
    def __init__(self, repo, config, scopes, now, pool):
        self.repo, self.config, self.scopes, self.pool = repo, config, scopes, pool
        self.local = None
        self.mysql = BrokerReadOnlyMySQL()
        self.schema = '`' + self.mysql.schema + '`'
        self.blacklist = '`' + self.mysql.blacklist_schema + '`.ads_facebook_post_blacklist'
        self.products = selected(config)
        self.end_epoch = int(now.timestamp())
        self.languages = sorted({language for language, _ in scopes})
        self.required_description = (any(required for _, required in scopes)
                                     or config.get('_page_caption_description')
                                     or '{{desc}}' in config.get('message_template', ''))
        self.deadline = time.monotonic() + config.get('_catalog_seconds', 3300)

    def select(self, sql, args=()):
        # Interactive Page reads use the same FIFO broker. Wait at this
        # particular read instead of discarding a completed catalog traversal.
        busy_until = time.monotonic() + 180
        attempt = 0
        while True:
            if time.monotonic() >= self.deadline:
                raise RepositoryError('fb_auto_catalog_scan_timeout', '素材目录分批读取超时', 409)
            try:
                return self.mysql.select(sql, args)
            except TemplateError as exc:
                attempt += 1
                busy = exc.code == 'source_busy' and time.monotonic() < busy_until
                # The broker also returns source_query_failed when its HTTP
                # connection closes during a main API restart. SELECT replay
                # is safe and only repeats this slice.
                reconnect = exc.code in {'source_connection_failed','source_query_failed'} and attempt < 3
                if not busy and not reconnect:
                    raise RepositoryError(exc.code, '素材目录只读查询暂不可用', 503) from exc
                time.sleep(min(attempt, 5))

    def read_text(self, sql, args, columns):
        projection = ','.join(f'{expression} AS `{name}`' for name, expression in columns)
        try:
            return self.select(sql.format(fields=projection), args)
        except RepositoryError as exc:
            if exc.code != 'source_readonly_check_failed':
                raise
        # The mysql CLI transports rows as XML. An XML-forbidden control
        # character can invalidate even a one-row, correctly read-only result.
        # Retry with an ASCII representation, through the same replica check.
        fields, prefix = [], []
        for name, expression in columns:
            for token, char in XML_ESCAPES.items():
                expression = f'REPLACE({expression},%s,%s)'
                prefix.extend((char, token))
            fields.append(f'{expression} AS `{name}`')
        rows = self.select(sql.format(fields=','.join(fields)), (*prefix, *args))
        return [{name: XML_ESCAPE_PATTERN.sub(lambda m: XML_ESCAPES[m[0]], value) if value is not None else None
                 for name, value in row.items()} for row in rows]

    def source_predicate(self):
        rule = self.config['material_rule']
        sql = ("s.data_source=%s AND s.product IN (" + placeholders(self.products) + ")"
               " AND s.type=2 AND s.is_delete=0 AND s.video_duration>0 AND s.video_duration BETWEEN %s AND %s")
        return sql, (self.config['material_data_source'], *self.products,
                     rule['duration_min_seconds'], rule['duration_max_seconds'])

    def index(self):
        if self.local:
            return self.local.index(self)
        bounds = self.select(f'SELECT MAX(id) hi FROM {self.schema}.ads_custom_source')[0]
        groups = defaultdict(list)
        if bounds['hi'] is None:
            return groups
        predicate, args = self.source_predicate()
        # Traverse disjoint ranges. The cursor resumes from the last returned
        # id if a range exceeds the shared broker's bounded response size.
        sql = f"""SELECT /*+ MAX_EXECUTION_TIME(8000) */ {{fields}}
                    FROM {self.schema}.ads_custom_source s FORCE INDEX(PRIMARY)
                   WHERE s.id BETWEEN %s AND %s AND {predicate} AND s.data_source_id=TRIM(s.data_source_id)
                     AND (LOWER(TRIM(s.language)) IN ({placeholders(self.languages)})
                          OR (LOWER(s.product)='dramawavesource' AND TRIM(COALESCE(s.language,''))=''))
                   ORDER BY s.id LIMIT 16000"""
        hi = int(bounds['hi'])
        def read_range(lo, end):
            part = defaultdict(list)
            while lo <= end:
                try:
                    rows = self.read_text(sql, (lo, end, *args, *self.languages),
                                          (('cid','TRIM(s.data_source_id)'),('lang',"LOWER(TRIM(COALESCE(s.language,'')))"),('id','s.id')))
                except RepositoryError as exc:
                    if exc.code not in {'source_query_timeout','source_query_failed','source_result_too_large'} or lo == end:
                        raise
                    middle = (lo + end) // 2
                    for section in (read_range(lo, middle), read_range(middle + 1, end)):
                        for key, mids in section.items():
                            part[key].extend(mids)
                    break
                for row in rows:
                    if row['cid']:
                        part[row['cid'], row['lang']].append(int(row['id']))
                if len(rows) < 16000:
                    break
                lo = max(int(row['id']) for row in rows) + 1
            return part
        def chunk(lo):
            return read_range(lo, min(hi, lo + 63999))
        for index, part in enumerate(self.pool.map(chunk, range(0, hi + 1, 64000)), 1):
            for key, mids in part.items():
                groups[key].extend(mids)
            if index % 20 == 0:
                print(f'fb_catalog_index ranges={index}/{hi // 64000 + 1}', flush=True)
        return groups

    def resource_apps(self):
        # aacn starts with (app_id, app). Walk its distinct app keys without
        # scanning episode rows. Android, iOS and any future app all participate.
        apps = []
        while True:
            after = ' AND app>%s' if apps else ''
            args = (self.config['app_id'], apps[-1]) if apps else (self.config['app_id'],)
            rows = self.select(f"""SELECT app FROM {self.schema}.ads_drama_resource FORCE INDEX(aacn)
                                    WHERE app_id=%s{after} ORDER BY app LIMIT 1""", args)
            if not rows:
                return apps
            apps.append(rows[0]['app'])

    def read_batches(self, fn, ids, size):
        def read(batch):
            try:
                return [fn(batch)]
            except RepositoryError as exc:
                if len(batch) < 2 or exc.code not in {'source_query_failed', 'source_query_timeout',
                                                      'source_result_too_large','source_readonly_check_failed'}:
                    raise
                middle = len(batch) // 2
                return read(batch[:middle]) + read(batch[middle:])
        for results in self.pool.map(read, batches(ids, size)):
            yield from results

    def drama_facts(self, ids):
        from features.x_tag_revenue.taxonomy import classification_index
        types = {str(t) for t in self.config['drama_rule'].get('resource_type_v2') or []}
        with_classes = bool(self.config.get('_profile_selection'))
        need_resources = self.required_description or with_classes
        apps = self.resource_apps() if need_resources and not self.local else []
        def chunk(batch):
            fields = [(name,'d.'+name) for name in ('id','content_id','app_id','name','language',
                                                     'series_code','resource_type','deploy_time','release_status')]
            fields.append(('resource_type_v2','CAST(d.resource_type_v2 AS CHAR)'))
            rows = self.read_text(f"""SELECT /*+ MAX_EXECUTION_TIME(8000) */ {{fields}}
                  FROM {self.schema}.ads_drama_info d FORCE INDEX(ac)
                 WHERE d.content_id IN ({placeholders(batch)}) AND d.app_id=%s
                   AND NOT EXISTS (SELECT 1 FROM {self.blacklist} b WHERE b.is_delete=0
                                    AND b.type=1 AND b.content_id=d.content_id)
                   AND NOT EXISTS (SELECT 1 FROM {self.schema}.ads_drama_info other FORCE INDEX(ac)
                                    JOIN {self.blacklist} b ON b.content_id=other.series_code
                                     AND b.is_delete=0 AND b.type=0
                                   WHERE other.content_id=d.content_id AND other.app_id=d.app_id)""",
                               (*batch, self.config['app_id']), fields)
            details = {}
            for row in rows:
                cid = row['content_id'].strip()
                if (str(row['release_status']) != '1' or not 0 < int(row['deploy_time'] or 0) <= self.end_epoch
                        or (types and str(row['resource_type_v2']) not in types)):
                    continue
                if cid not in details or int(details[cid]['id']) < int(row['id']):
                    details[cid] = row
            resources = []
            descriptions = {}
            if details and (apps or (need_resources and self.local)):
                filter_type = '' if with_classes else ' AND r.type=2'
                columns = [(name,'r.'+name) for name in ('content_id','app_id','language')]
                if with_classes:
                    columns.extend((('series_code','r.series_code'),('labels','r.labels')))
                if self.required_description:
                    columns.append(('description','CASE WHEN r.type=2 THEN BINARY TRIM(r.`desc`) ELSE NULL END'))
                resources = self.local.resources(details) if self.local else self.read_text(f"""SELECT /*+ MAX_EXECUTION_TIME(8000) */ DISTINCT {{fields}}
                         FROM {self.schema}.ads_drama_resource r FORCE INDEX(actcld)
                        WHERE r.app IN ({placeholders(apps)}) AND r.content_id IN ({placeholders(details)})
                          AND r.app_id=%s{filter_type}""", (*apps, *details, self.config['app_id']), columns)
                for row in resources:
                    text = row.get('description') if self.required_description else None
                    if text:
                        key = (row['content_id'].strip(), str(row['language'] or '').strip().lower())
                        previous = descriptions.setdefault(key, text)
                        if previous != text:
                            descriptions[key] = None
            classifications, profile_error = {}, ''
            if details and with_classes:
                # Description differences can split otherwise identical rows.
                # The original taxonomy consumes distinct resource identities.
                unique = {(r['content_id'], r['app_id'], r['language'], r['series_code'], r['labels']): r
                          for r in resources}
                try:
                    classifications = classification_index(list(unique.values()),
                        [r for r in rows if r['content_id'].strip() in details])
                except Exception:
                    profile_error = 'candidate_metadata_unavailable'
            return details, {k: _description(v) for k, v in descriptions.items() if v}, classifications, profile_error

        facts, descriptions, classes, error = {}, {}, {}, ''
        processed = 0
        for detail, copy, labels, failed in self.read_batches(chunk, ids, 1000 if self.local else 144):
            facts.update(detail)
            descriptions.update(copy)
            classes.update(labels)
            error = error or failed
            processed += 1
            if processed % 25 == 0:
                print(f'fb_catalog_metadata batches={processed} eligible={len(facts)}', flush=True)
        return facts, descriptions, {} if error else classes, error

    def hydrate(self, ids):
        if self.local:
            return self.local.hydrate(ids)
        predicate, args = self.source_predicate()
        def chunk(batch):
            columns = [(name,'s.'+name) for name in ('id','url','name','tag_name','product','video_duration')]
            columns.extend((('cid','TRIM(s.data_source_id)'),('lang','LOWER(TRIM(s.language))')))
            return self.read_text(f"""SELECT /*+ MAX_EXECUTION_TIME(8000) */ {{fields}}
                      FROM {self.schema}.ads_custom_source s FORCE INDEX(PRIMARY)
                     WHERE s.id IN ({placeholders(batch)}) AND {predicate}""", (*batch, *args),
                     columns)
        result = {}
        for rows in self.read_batches(chunk, ids, 1100):
            for row in rows:
                url = _https(row['url'])
                if url:
                    result[int(row['id'])] = (row, url)
        return result


def choices(groups, scores, blocked, limit, per_drama):
    """Exact top-N per portrait bucket. The per-drama bound is within each language."""
    buckets = defaultdict(list)
    for cid, bucket, drama_rank, ids in groups:
        available = (mid for mid in ids if mid not in blocked)
        for mid in islice(available, per_drama):
            buckets[bucket].append((drama_rank, scores[mid] if mid in scores else scores[None], mid, cid))
    return sorted(item for bucket in buckets.values() for item in nsmallest(limit, bucket))


def snapshots(repo, config, scopes):
    if not scopes:
        return {}
    now = repo.now_fn()
    from features.social_material_effects.selection import pin_facebook_config
    config = pin_facebook_config(config, [lang for lang,_ in scopes], now)
    now = config.get('_social_now', now)
    day = now.astimezone(timezone(timedelta(hours=8))).date()
    dates = tuple((day - timedelta(days=i)).isoformat() for i in range(config['metric_window_days'], 0, -1))
    metrics = repo.metric_store.load_metric_window(product=config['metric_product'],
                                                   platform=config['metric_platform'], dates=dates)
    from .planning_catalog import open_for_plan
    with ExitStack() as stack, ThreadPoolExecutor(max_workers=2) as pool:
        cat = Catalog(repo, config, scopes, now, pool)
        cat.local = open_for_plan(config, now)
        if cat.local:
            stack.callback(cat.local.db.close)
            print('fb_catalog_shared_snapshot', flush=True)
        raw = cat.index()
        zero = MetricTotals()
        drama_rule, rule = config['drama_rule'], config['material_rule']
        ids = sorted({cid for cid, _ in raw if matches(metrics.by_drama.get(cid, zero), drama_rule)})
        print(f'fb_catalog_index_complete sources={len(ids)}', flush=True)
        facts, descriptions, classes, profile_error = cat.drama_facts(ids)
        print(f'fb_catalog_facts sources={len(ids)} eligible={len(facts)}', flush=True)
        by_group = defaultdict(list)
        for (cid, raw_lang), mids in raw.items():
            if cid in facts:
                lang = raw_lang or page_language(facts[cid]['language'])
                if lang in cat.languages and ((lang, False) in scopes or descriptions.get((cid, lang))):
                    by_group[lang, cid].extend(mids)
        del raw
        limit = min(repo.candidate_limit, config.get('_candidate_limit', repo.candidate_limit))
        per_drama = min(limit, config.get('_candidate_per_drama', 20)) if config.get('drama_cooldown_hours') else limit
        from features.social_material_effects.selection import facebook_rules
        social_by_lang = {lang:facebook_rules(config,lang,now=now) for lang in cat.languages}
        drama_population = None
        if config['drama_rule'].get('social_top_percent') is not None:
            from .social_population import drama_populations
            drama_population = drama_populations(cat.mysql, config, metrics, social_by_lang, 0,
                                                 cat.end_epoch, select=cat.select)
        deferred = bool(config.get('_drama_depths')) and any(s.percent_active for s in social_by_lang.values())
        allowed_dramas = {}
        for lang, social in social_by_lang.items():
            population = drama_population[lang] if drama_population is not None else None
            # The full known-metric population is shared. Apply the percentage
            # only after removing titles that have filled this Page's two slots.
            allowed_dramas[lang] = population if deferred else social.retain('drama', population or ())
        social_material_sort = rule['sort_by'].startswith('x_')
        scores = {None:(True,0) if social_material_sort else rank(zero,rule)}
        eligible_zero = matches(zero, rule)
        # Material metrics are keyed by both drama and material. Numeric IDs of
        # the fetched index are globally unique, including when an old metric
        # generation describes a material that subsequently changed dramas.
        history = metrics.by_material
        scope_groups = defaultdict(list)
        for (lang, cid), mids in by_group.items():
            social = social_by_lang[lang]
            if (not social.matches('drama',cid) or
                    (allowed_dramas[lang] is not None and cid not in allowed_dramas[lang])):
                continue
            eligible = []
            for mid in mids:
                if social.rules and not social.matches('material',cid,mid):
                    continue
                if deferred and social.percent_rules['material'] is not None and social.percentile_value(
                        'material', (cid, str(mid)), social.percent_rules['material']['metric']) is None:
                    continue
                totals = history.get((cid, str(mid)))
                if totals is None:
                    if eligible_zero:
                        eligible.append(mid)
                elif matches(totals, rule):
                    if not social_material_sort:
                        scores[mid] = rank(totals,rule)
                    eligible.append(mid)
            if not eligible:
                continue
            if social_material_sort:
                scores.update((mid,social.rank('material',cid,mid)) for mid in eligible)
            eligible.sort(key=lambda mid: (scores.get(mid, scores[None]), mid))
            classification = classes.get((cid, profile_language(lang)), {})
            bucket = (classification.get('audience', 'unmarked'), tuple(sorted(classification.get('themes') or [])))
            drama_rank = social.rank('drama',cid) if social.sorts('drama') else rank(metrics.by_drama.get(cid,zero),drama_rule)
            group = (cid,bucket,drama_rank,eligible)
            if (lang, False) in scopes:
                scope_groups[lang, False].append(group)
            if (lang, True) in scopes and descriptions.get((cid, lang)):
                scope_groups[lang, True].append(group)
        page_ranks, allowed_materials = {}, {}
        for lang, social in social_by_lang.items():
            keys = ((cid,str(mid)) for (scope_lang,_),groups in scope_groups.items() if scope_lang == lang
                    for cid,_,_,mids in groups for mid in mids)
            if deferred:
                ranks = PagePercentiles(social, allowed_dramas[lang] or (), keys)
                page_ranks[lang] = ranks
                allowed_materials[lang] = ranks.ordered.get('material')
            else:
                allowed_materials[lang] = social.retain('material', keys)
        for scope, groups in scope_groups.items():
            keep = allowed_materials[scope[0]]
            if keep is not None:
                scope_groups[scope] = [(cid,bucket,ranked,[mid for mid in mids if (cid,str(mid)) in keep])
                                      for cid,bucket,ranked,mids in groups]
        del by_group
        print(f'fb_catalog_ranked scopes={len(scopes)} classes={len(classes)}', flush=True)
        blocked, loaded = set(), {}
        while True:
            selected_rows = {}
            for scope in scopes:
                lang = scope[0]
                depth = shared_limit(config, lang, limit, per_drama)
                copies = per_drama
                if config.get('_automatic_depth'):
                    # Keep enough edits of each story for every Page and its
                    # existing reservations. A different title can be completely
                    # blocked on an individual Page, even in the same bucket.
                    copies = max(copies, config['_automatic_depth'])
                    depth = sum(len(ids) for _, _, _, ids in scope_groups[scope])
                if deferred:
                    # Do not truncate the material ranking before the Page-specific
                    # percentiles. Only rows with observed metrics need hydration.
                    depth = sum(len(ids) for _, _, _, ids in scope_groups[scope])
                    if allowed_materials[lang] is not None:
                        copies = depth
                selected_rows[scope] = choices(scope_groups[scope], scores, blocked, depth, copies)
            needed = {mid: (scope[0], cid) for scope, rows in selected_rows.items() for _, _, mid, cid in rows
                      if mid not in loaded}
            if not needed:
                break
            print(f'fb_catalog_hydrate requested={len(needed)} already_loaded={len(loaded)}', flush=True)
            details = cat.hydrate(sorted(needed))
            for mid, (lang, cid) in needed.items():
                pair = details.get(mid)
                if pair:
                    row, url = pair
                    resolved = row['lang'] or (page_language(facts[cid]['language'])
                                                if row['product'].casefold() == 'dramawavesource' else '')
                    if row['cid'] == cid and resolved == lang:
                        drama, mat, fact = metrics.by_drama.get(cid, zero), history.get((cid, str(mid)), zero), facts[cid]
                        loaded[mid] = MaterialCandidate(str(mid), cid, url, str(row['name'] or '')[:500],
                            str(fact['name'] or '')[:500], lang, _decimal(row['video_duration']), mat.spend, mat.roas,
                            drama.spend, drama.roas, str(fact['resource_type_v2'] or ''), descriptions.get((cid, lang), ''),
                            str(row['tag_name'] or '').strip()[:255], int(fact['deploy_time']),social_by_lang[lang].audit(cid,mid))
                        continue
                blocked.add(mid)
            if all(mid in loaded for mid in needed):
                break
        return {scope: CandidateSnapshot(tuple(loaded[mid] for _, _, mid, _ in rows), tuple(metrics.generation_ids),
                                         dates, classes, profile_error, page_ranks.get(scope[0]))
                for scope, rows in selected_rows.items()}
