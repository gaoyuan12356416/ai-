"""Immutable serving copy of verified ads_ai facts; HTTP never queries source SQL."""
import json
import os
import sqlite3
import threading
from collections import OrderedDict, defaultdict
from functools import lru_cache
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from .adapters import CatalogErrors, PLATFORMS
from .backend_scope import SCOPE
from .read_index import DailyEffects, PeriodIndex, read_catalog
from .report import ReportError, SHORTS, SHORTS_SOURCE, YT_SOURCE, parameters, summarize, table_view

DEFAULT_ROOT = '/mnt/data-disk/social-analytics-warehouse'
_lock = threading.Lock()
_catalog_cache = {}
_ownership_lock = threading.Lock()
_ownership_cache = OrderedDict()
_recent_lock = threading.Lock()
_recent = OrderedDict()
_effects = DailyEffects()


def configured_root(app):
    return app.get('SOCIAL_ANALYTICS_WAREHOUSE_ROOT') or os.environ.get('SOCIAL_ANALYTICS_WAREHOUSE_ROOT')


def current(root):
    try:
        manifest = json.loads((Path(root) / 'current.json').read_text(encoding='utf-8'))
        path = (Path(root) / manifest['database']).resolve()
        if path.parent != (Path(root) / 'snapshots').resolve() or path.suffix != '.sqlite3':
            raise ValueError('invalid_snapshot_path')
        return manifest, path
    except (OSError, ValueError, KeyError):
        raise ReportError('数仓报表尚未完成首次同步，请稍后刷新', 503) from None


def connect(path):
    db = sqlite3.connect(path.as_uri() + '?mode=ro&immutable=1', uri=True, timeout=3)
    db.execute('PRAGMA query_only=ON')
    return db


def catalogs(root, platforms, snapshot=None):
    manifest, path = snapshot or current(root)
    key = (path, manifest['version'])
    with _lock:
        cached = _catalog_cache.get(key)
        if cached is None:
            _catalog_cache.clear()
            _effects.clear()
            with closing(connect(path)) as db:
                cached = read_catalog(db)
            _catalog_cache[key] = cached
    rows = cached if tuple(platforms) == tuple(PLATFORMS) else [r for r in cached if r['platform'] in platforms]
    return rows, catalog_errors(manifest, platforms), manifest, path


def catalog_errors(manifest, platforms):
    errors = CatalogErrors()
    errors.update(manifest.get('catalog_errors', {}))
    errors.source_metadata = manifest.get('source_metadata', {})
    if 'tiktok' in platforms and 'tiktok:2250' not in manifest.get('coverage', {}):
        errors['tiktok:2250'] = 'TikTok 历史数据尚未完成首次同步'
    return errors


def read_catalogs(app, platforms):
    catalog, errors, _, _ = catalogs(configured_root(app), platforms, app.get('SOCIAL_ANALYTICS_FROZEN_SNAPSHOT'))
    return catalog, errors


def period_index(root, snapshot, platforms, end):
    # Campaign keys include platform. A complete index can answer a subset
    # query, but a subset can never establish ownership for a broader query.
    version = (snapshot[1], snapshot[0]['version'])
    key = (version, end, tuple(platforms))
    with _ownership_lock:
        for candidate in ((version, end, tuple(PLATFORMS)), key):
            if candidate in _ownership_cache:
                _ownership_cache.move_to_end(candidate)
                return _ownership_cache[candidate]
        for old in list(_ownership_cache):
            if old[0] != version:
                del _ownership_cache[old]
        while len(_ownership_cache) >= 2:
            _ownership_cache.popitem(last=False)
        catalog, _, _, _ = catalogs(root, platforms, snapshot)
        index = PeriodIndex(catalog, end)
        _ownership_cache[key] = index
        return index


# The incident started mid-day on Dec 18. The partial first day still
# has more clicks than installs. Compare the four verified incident days
# against the last intact UTC day in this same immutable generation.
@lru_cache(maxsize=12)
def _reference_traffic(path, platform):
    with closing(connect(path)) as db:
        return db.execute("""SELECT SUM(json_extract(payload, '$.clicks')),
            SUM(json_extract(payload, '$.views')), SUM(json_extract(payload, '$.installs'))
            FROM effects WHERE platform=? AND dt='2026-12-17'""", (platform,)).fetchone()


def _traffic_sample(metrics, daily):
    # Observe the physical feed before actor, campaign and Shorts selection.
    # Never expose the unfiltered totals, or judge health from a small group.
    for metric in metrics:
        platform, day = metric[:2]
        if day >= '2026-12-18':
            values = metric[6]
            sample = daily[platform, day]
            sample[0] += values.get('clicks', 0)
            sample[1] += values.get('views', 0)
            sample[2] += values.get('installs', 0)
        yield metric


def _traffic_gap(path, platform, day, clicks, views, installs):
    if installs < 10:
        return False
    # Both signals collapsed. A zero on a single link or an installation
    # rate above 100% by itself is not a collection failure.
    if clicks * 5 < installs and views < installs:
        return True
    if '2026-12-18' <= day <= '2026-12-21':
        c, v, n = _reference_traffic(path, platform)
        return bool(n and c and v and clicks * n * 5 < c * installs * 3
                    and views * n * 5 < v * installs * 3)
    return False


def _mark_traffic(report, params, path, daily):
    affected = defaultdict(set)
    for (platform, day), counts in daily.items():
        if _traffic_gap(path, platform, day, *counts):
            affected[platform].add(day)
    gaps = {p: sorted(affected['youtube' if p == SHORTS else p]) for p in params['report_platforms']}
    gaps = {p: dates for p, dates in gaps.items() if dates}
    if not gaps:
        return

    def mark(row):
        if row.get('data_status') == 'unavailable':
            return
        row.update(traffic_incomplete=True, install_rate=None)
        for field in ('clicks', 'views'):
            row['received_' + field] = row[field]
            row[field] = None
        if row.get('data_status') == 'complete':
            row['data_status'] = 'partial'
            row['traffic_only_partial'] = True

    quality = report['quality']
    quality['complete_except_traffic'] = quality['complete']
    quality['complete'] = False
    report['meta']['traffic_incomplete_dates'] = gaps
    for p, dates in gaps.items():
        mark(report['platform_totals'][p])
        channel = quality['platforms'][p]
        for item in (channel, *channel['sources'].values()):
            item['traffic_incomplete_dates'] = dates
            if item['state'] == 'complete':
                item['state'] = 'partial'
            if 'totals' in item:
                mark(item['totals'])
            # Keep the raw reconciliation identity intact for audit.
            for key in ('source_totals', 'attributed_totals', 'unmatched_totals', 'excluded_totals'):
                item[key].update(traffic_incomplete=True, install_rate=None)
    for key in ('unmatched_totals', 'excluded_totals'):
        quality[key].update(traffic_incomplete=True, install_rate=None)
    mark(report['totals'])
    for row in (*report['trend'], *report['all_rows']):
        if any(p in gaps and ('date' not in row or row['date'] in gaps[p])
               for p in row.get('platforms', params['report_platforms'])):
            mark(row)
    # Rebuild order, pages and top ten after removing incomplete denominators.
    report.update(table_view(report['all_rows'], params))
    report['warnings'].append('部分日期的落地页点击和访问回传不完整，相关安装率暂不计算。')


def build_report(app, actor, query, *, include_titles=False, export=False):
    params = parameters(query, split_shorts=not app.get('SOCIAL_ANALYTICS_LEGACY_YOUTUBE'))
    root = configured_root(app)
    snapshot = app.get('SOCIAL_ANALYTICS_FROZEN_SNAPSHOT') or current(root)
    from .prepared_views import pack_report, present, read_prepared
    view_key = None
    if not app.get('SOCIAL_ANALYTICS_BUILDING_VIEWS') and not actor.get('_system_report'):
        prepared = read_prepared(root, snapshot[0], actor, params, include_titles)
        if prepared is not None:
            return prepared
        now = datetime.now(timezone.utc)
        view_key = (snapshot[1], snapshot[0]['version'], now.date(), actor.get('tenant_key'), actor.get('role'),
                    actor.get('user_id'), params['split_shorts'], params['start'], params['end'],
                    tuple(params['groups']), params['search'],
                    tuple((k, tuple(sorted(v))) for k, v in params['filters'].items()), include_titles)
        with _recent_lock:
            payload = _recent.get(view_key)
            if payload is not None:
                _recent.move_to_end(view_key)
        if payload is not None:
            cached = present(json.loads(payload), snapshot[0], params, include_titles, now)
            if cached is not None:
                return cached
    manifest, path = snapshot
    errors = catalog_errors(manifest, params['platforms'])
    index = period_index(root, snapshot, params['platforms'], params['end'])
    catalog = index.events(params)
    coverage = {key: [day for day in values if params['start'] <= day <= params['end']]
                for key, values in manifest['coverage'].items()}
    with closing(connect(path)) as db:
        daily = defaultdict(lambda: [0, 0, 0])
        metrics = _traffic_sample(_effects.read(db, snapshot, params), daily)
        report = summarize(catalog, metrics, actor, params, manifest['generated_at'],
                           catalog_errors=errors, source_metadata=errors.source_metadata,
                           metric_coverage=coverage, iaa_coverage=manifest.get('iaa_coverage', {}),
                           ownership=index.ownership, indexed=True)
        attach_titles = include_titles and 'drama' in params['groups']
        if attach_titles:
            title_values = {row[0]: json.loads(row[1]) for row in db.execute('SELECT content_id,payload FROM titles')}
    age = max(0, (datetime.now(timezone.utc) - datetime.fromisoformat(manifest['generated_at'])).total_seconds())
    report['meta'].update(content_scope=SCOPE, data_source='ads_ai_hourly_warehouse',
                          warehouse_version=manifest['version'], refresh_interval_seconds=3600,
                          snapshot_age_seconds=round(age), snapshot_stale=age > 7200,
                          range_start=manifest['start'], range_end=manifest['end'])
    report['warnings'][:2] = [
        '按所选 UTC 日期统计历史内容产生的效果，成功发布按已确认的回执去重。',
        '数仓每小时更新。TikTok 按站点、campaign ID 和完整活动名匹配已发布短链；待归属效果单列在授权管理员的渠道总额内。' if 'tiktok' in params['platforms'] else
        '人员按冻结 campaign ID 归属，Facebook 同时核对冻结 Page 和素材 ID。数仓每小时更新。',
    ]
    if age > 7200:
        report['warnings'].append('数仓更新已延迟，当前显示上次成功同步的数据；请核对更新时间。')
    from .bill_income import FIRST_DAY
    expected = {source: set(dates) for source, dates in coverage.items()
                if source.split(':')[0] in params['platforms']}
    missing = {source: sorted(day for day in dates if day >= FIRST_DAY
                              and day not in manifest.get('iaa_coverage', {}).get(source, ()))
               for source, dates in expected.items()}
    if SHORTS in params['report_platforms']:
        missing[SHORTS_SOURCE] = missing.get(YT_SOURCE, [])
        if 'youtube' not in params['report_platforms']:
            missing.pop(YT_SOURCE, None)
    report['meta']['iaa_missing_dates'] = {source: dates for source, dates in missing.items() if dates}
    tt_pending = set(missing.get('tiktok:2250', ()))
    if tt_pending:
        report['quality']['complete'] = False
        quality = report['quality']['platforms']['tiktok']
        for state in (quality, quality['sources']['2250']):
            if state['state'] == 'complete':
                state['state'] = 'partial'
        for row in [report['totals'], report['platform_totals']['tiktok'], quality['sources']['2250']['totals'],
                    *report['trend'], *report['all_rows'], *report['ranking']]:
            if ('tiktok' in row.get('platforms', params['platforms'])
                    and ('date' not in row or row['date'] in tt_pending)):
                row['iaa_pending'] = True
                if row['data_status'] == 'complete':
                    row['data_status'] = 'partial'
    if any(missing.values()):
        report['warnings'].append('部分站点或日期的 IAA 广告收入待回传。总收入包含已到的充值和广告收入。')
    if params['start'] < manifest['start'] or params['end'] > manifest['end']:
        report['warnings'].append('所选日期包含尚未入仓的日期，缺失部分不按零统计。')
    _mark_traffic(report, params, path, daily)
    if attach_titles:
        for row in report['all_rows']:
            row.update(title_values.get(row['drama'], {'drama_english_name': '', 'drama_english_status': 'missing'}))
    if view_key is not None and len(report['all_rows']) <= 1500:
        payload = pack_report(report)
        if len(payload) <= 2 * 1024 * 1024:
            with _recent_lock:
                _recent[view_key] = payload
                _recent.move_to_end(view_key)
                while len(_recent) > 12:
                    _recent.popitem(last=False)
    return report
