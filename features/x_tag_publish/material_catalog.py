"""Request-local product catalogs for tag auto publishing.

Mobo story IDs remain in their own catalog; no DramaWave identity, release
date, advertising metrics or label mapping is borrowed for those stories.
"""
import copy
import hashlib
import logging
import os
from datetime import datetime, timezone

from features import material_upload_time
from features.material_products import MOBO_PRODUCTS, material_language_sql
from features.x_auto_posts.repositories import BlacklistSnapshot, DramaSourceRow, MetricWindowSnapshot


def upcoming_plan(source, config, now):
    from features.material_products import selected
    from features import moboreels_upcoming
    window = config.get('drama_launch_window_days', 0)
    if (not moboreels_upcoming.applies(window)
            or config.get('drama_rule', {}).get('resource_type_v2')
            or not any(p.casefold() in MOBO_PRODUCTS for p in selected(config))):
        return None
    epoch = int(now.timestamp())
    try:
        return moboreels_upcoming.discover(source._stream_select, source.schema, window,
                                           epoch, material_config=config)
    except Exception as exc:
        # Freeze the original scan time. A read failure must not prevent other
        # products or templates from getting their normal slots.
        logging.getLogger(__name__).warning('Mobo discovery deferred: %s', type(exc).__name__)
        return {'policy': 'mobo_upcoming_v1', 'scanned_at': epoch}


class CatalogSource:
    def __init__(self, original, products, *, window=0, now_epoch=None, upload_bounds=None):
        self.original = original
        self.products = tuple(products)
        self.mobo_products = tuple(p for p in products if p.casefold() in MOBO_PRODUCTS)
        self.has_dramawave = any(p.casefold() not in MOBO_PRODUCTS for p in products)
        self.mobo_ids = set()
        self.dramawave_ids = set()
        self.mobo_metric_error = None
        self.upcoming = None
        self.watching = False
        self.source_material_count = None
        self.mobo_ready_times = {}
        self.window = window
        self.now_epoch = now_epoch
        self.upload_bounds = upload_bounds

    def assess_upcoming(self, plan, request):
        from features import moboreels_upcoming
        self.upcoming = moboreels_upcoming.assess(self.original._stream_select, self.schema, plan,
                                                  request.language, int(request.now.timestamp()))
        self.mobo_ready_times = {cid: row['at'] for cid, row in self.upcoming.ready.items()}
        scoped = set(self.upcoming.ready) | set(self.upcoming.pending)
        hints = [plan['stories'][sid].get('source_material_count') for sid in scoped]
        if hints and all(count is not None for count in hints):
            self.source_material_count = sum(hints)

    def upcoming_summary(self):
        if self.upcoming is None:
            return {'status': 'catalog_temporarily_unavailable'}
        return {'ready': len(self.upcoming.ready), 'pending': len(self.upcoming.pending),
                'retry_at': self.upcoming.retry_at, 'source_material_count': self.source_material_count}

    def __getattr__(self, name):
        return getattr(self.original, name)

    def blacklist_snapshot(self):
        if self.has_dramawave:
            return self.original.blacklist_snapshot()
        return BlacklistSnapshot(frozenset(), frozenset(), datetime.now(timezone.utc).isoformat(),
                                 0, hashlib.sha256(b'moboreels:independent-story-namespace').hexdigest())

    def list_drama_rows(self, **kwargs):
        rows = list(self.original.list_drama_rows(**kwargs)) if self.has_dramawave else []
        self.dramawave_ids = {row.content_id for row in rows}
        if self.watching and self.upcoming is None:
            # ProfileSelector retains the discovery error for a Mobo-only/empty
            # result. A failed Mobo read must not hide an eligible sibling product.
            return rows
        if self.upcoming is not None:
            for sid, detail in self.upcoming.ready.items():
                self.mobo_ids.add(sid)
                rows.append(DramaSourceRow(sid, sid, sid, kwargs['language'], '', detail['at'],
                                           0, 1, detail['name'], 'Moboreels', catalog='moboreels'))
            return rows
        # Legacy DramaWave resource classifications do not describe Mobo titles.
        if kwargs.get('resource_types'):
            return rows
        from features.x_posts.moboreels import LANGUAGES
        from features.moboreels_library.settings import read_env_file
        from features.moboreels_library.macro_client import MoboreelsLinkError
        language = kwargs['language']
        from features.hit_drama_target import target_language
        lang_ids = [key for key, value in LANGUAGES.items() if target_language(value) == target_language(language)]
        if not lang_ids:
            return rows
        config = read_env_file(os.environ.get('MOBOREELS_MACRO_ENV_FILE', '/etc/moboreels-macro.env'))
        institution = os.environ.get('MOBOREELS_INSTITUTION_USER_ID', config.get('MOBOREELS_INSTITUTION_USER_ID', ''))
        if not institution:
            raise MoboreelsLinkError('Moboreels 自动选剧机构范围尚未配置')
        placeholders = ','.join(['%s'] * len(self.mobo_products))
        from features import moboreels_launch_time as launch
        # Explicit hit requests clear the window after adapting this source.
        window = self.window if kwargs.get('deploy_since_epoch') is not None else 0
        time_sql, time_params = launch.window_sql(window, self.now_epoch) if window else ('', ())
        upload_sql, upload_params = material_upload_time.predicate(self.upload_bounds)
        sql = f'''SELECT d.story_id,d.story_name,d.source_publish_time FROM ads_ai.cdreader_koc_drama d
          WHERE d.institution_user_id=%s AND d.project_type=2 AND d.is_show=1 AND d.lang_id=%s
            {time_sql}
            AND EXISTS (SELECT 1 FROM `{self.schema}`.ads_custom_source s
              WHERE s.data_source_id=d.story_id AND s.data_source=%s
                AND s.product IN ({placeholders}) AND s.type=2 AND s.is_delete=0
                AND {material_language_sql(self.mobo_products)}=LOWER(%s) {upload_sql})
          ORDER BY d.story_id LIMIT 10001'''
        candidates = list(self.original._stream_select(sql,
            (institution, lang_ids[0], *time_params, self.material_data_source, *self.mobo_products, language, *upload_params)))
        if len(candidates) > 10000:
            raise MoboreelsLinkError('Moboreels 候选范围过大，请缩小素材池')
        for row in candidates:
            sid = str(row['story_id'])
            if not launch.matches(row.get('source_publish_time'), window, self.now_epoch):
                continue
            at = launch.parse(row.get('source_publish_time')) if window else 0
            if window:
                self.mobo_ready_times[sid] = at
            self.mobo_ids.add(sid)
            rows.append(DramaSourceRow(sid, sid, sid, language, '', at, 0, 1,
                                       str(row['story_name']), 'Moboreels', catalog='moboreels'))
        return rows


class CatalogMetrics:
    def __init__(self, original, source):
        self.original, self.source = original, source

    def load(self, **kwargs):
        from .paid_metrics import CatalogWindow, load
        ids = tuple(i for i in kwargs['content_ids'] if i in self.source.dramawave_ids)
        original = MetricWindowSnapshot(kwargs['platform'], (), {}, {})
        if self.source.has_dramawave:
            original = self.original.load(**dict(kwargs, content_ids=ids))
        self.source.mobo_metric_error = None
        try:
            mobo = load(self.source, **kwargs)
        except Exception as exc:
            if not self.source.has_dramawave:
                raise
            # A Mobo read failure cannot change a healthy sibling product's
            # ranking or turn missing paid metrics into fabricated zeros.
            self.source.mobo_metric_error = exc
            mobo = None
        return CatalogWindow(original, mobo)


def for_request(selector, request):
    products = request.rules.material_products
    if isinstance(selector.source, CatalogSource) or not any(p.casefold() in MOBO_PRODUCTS for p in products):
        return selector
    # A shallow clone preserves the claimed store and the same per-thread audit
    # context, without mutating a selector shared by concurrent requests.
    result = copy.copy(selector)
    result.source = CatalogSource(selector.source, products, window=request.rules.drama.launch_window_days,
                                  upload_bounds=request.upload_bounds,
                                  now_epoch=int((request.now or datetime.now(timezone.utc)).timestamp()))
    result.metrics = CatalogMetrics(selector.metrics, result.source)
    return result
