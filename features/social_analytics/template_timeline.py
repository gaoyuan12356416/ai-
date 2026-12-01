"""Read-only template switch history; publication counts come from the report resolver."""
import logging
import os
from collections import defaultdict
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3

from .adapters import snapshot
from .publish_templates import NAMES

UTC = timezone.utc
MAIN_DB = '/mnt/data-disk/root-storage-20260915/rootfs/root/drama_material_service/data/drama_material_jobs.sqlite3'
EVENTS = ('template_created', 'template_updated', 'template_enabled', 'template_disabled', 'template_deleted')
FB_ACTIONS = {
    'create_fb_auto_publish_template': 'disabled',
    'update_fb_auto_publish_template': 'disabled',
    'enable_fb_auto_publish_template': 'enabled',
    'disable_fb_auto_publish_template': 'disabled',
    'delete_fb_auto_publish_template': 'deleted',
}


def timestamp(value):
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
        return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)
    except (TypeError, ValueError):
        return None


def intervals(created, events, current_state, updated, enabled_at, start, end, now):
    """Half-open intervals, UTC. Missing history stays unknown, never inferred from posts."""
    created, updated, enabled_at = map(timestamp, (created, updated, enabled_at))
    points = [(timestamp(at), order, state) for at, order, state in events if timestamp(at)]
    points = [point for point in points if point[0] <= now]
    points.sort(key=lambda point: (point[0], point[1]))
    # A persisted enabled_at is an actual transition timestamp, unlike updated_at.
    if current_state == 'enabled' and enabled_at and (not points or enabled_at > points[-1][0]):
        points.append((enabled_at, 10**18, 'enabled'))
    if points and points[-1][2] != current_state:
        # A maintenance write may bypass events. Do not extend an obsolete state.
        last = points.pop()
        points.append((last[0], last[1], 'unknown'))
        points.append((max(updated or now, last[0]), 10**18 + 1, current_state))
    elif not points and updated:
        points.append((updated, 10**18 + 1, current_state))
    points.sort(key=lambda point: (point[0], point[1]))
    state, cursor, result = 'unknown', start, []

    def append(stop):
        nonlocal cursor
        stop = min(stop, end, now)
        if stop > cursor:
            if result and result[-1]['state'] == state and result[-1]['end'] == cursor.isoformat():
                result[-1]['end'] = stop.isoformat()
            else:
                result.append(dict(start=cursor.isoformat(), end=stop.isoformat(), state=state))
            cursor = stop

    if created and created > start:
        state = 'not_created'
        append(created)
        state = 'unknown'
    for at, _, next_state in points:
        if created and at < created:
            continue
        if at <= start:
            state = next_state
            continue
        append(at)
        state = next_state
        if cursor >= min(end, now):
            break
    append(end)
    if now < end:
        result.append(dict(start=max(now, start).isoformat(), end=end.isoformat(), state='future'))
    return result


def read_sources(app):
    users, histories, templates, warnings = defaultdict(set), defaultdict(list), {}, []
    main = app.get('SOCIAL_ANALYTICS_TEMPLATE_AUDIT_DB_PATH') or os.environ.get('SOCIAL_ANALYTICS_TEMPLATE_AUDIT_DB_PATH') or MAIN_DB
    try:
        with snapshot(main) as db:
            for row in db.execute('SELECT user_id,tenant_key FROM drama_admin_user'):
                if row['tenant_key']:
                    users[row['user_id']].add(row['tenant_key'])
            placeholders = ','.join('?' for _ in FB_ACTIONS)
            for row in db.execute('SELECT id,action,target_id,created_at FROM drama_admin_audit_log '
                                  'WHERE target_type=? AND action IN (' + placeholders + ') ORDER BY id',
                                  ['fb_auto_publish_template', *FB_ACTIONS]):
                histories['facebook:' + row['target_id']].append(
                    (row['created_at'], row['id'], FB_ACTIONS[row['action']]))
    except (OSError, sqlite3.Error):
        warnings.append('部分模板身份或 Facebook 启停历史暂不可读，缺失区间标为未知。')
        logging.getLogger(__name__).warning('Template audit history unavailable', exc_info=True)
    for source, (label, setting, default, table) in NAMES.items():
        path = app.get(setting) or os.environ.get(setting) or default
        if not Path(path).is_file():
            warnings.append(label + ' 模板记录暂不可读。')
            continue
        try:
            with snapshot(path) as db:
                for raw in db.execute('SELECT * FROM ' + table):
                    row = dict(raw)
                    key = source + ':' + str(row['id'])
                    owner = row.get('created_by_user_id') or row.get('created_by') or ''
                    tenant = row.get('created_by_tenant_key') or (next(iter(users[owner])) if len(users[owner]) == 1 else '')
                    templates[key] = dict(
                        template=key, label=('%s #%s %s' % (label, row['id'], row['name'])).rstrip(),
                        platform='x' if source == 'x_tag' else 'tiktok' if source == 'tt_promotion' else source,
                        owner=owner, tenant=tenant,
                        current_state='deleted' if row.get('deleted_at_utc') else
                            row.get('status') or ('enabled' if row.get('enabled') else 'disabled'),
                        created=row.get('created_at_utc') or row.get('created_at'),
                        updated=row.get('deleted_at_utc') or row.get('updated_at_utc') or row.get('updated_at'),
                        enabled_at=row.get('enabled_at_utc'))
                if source != 'facebook':
                    event_table = table.replace('_template', '_event')
                    # Template operations have no run/task. Use the existing run index.
                    for row in db.execute('SELECT id,event_type,details_json,created_at FROM ' + event_table +
                                          ' WHERE run_id IS NULL AND task_id IS NULL AND event_type IN (' +
                                          ','.join('?' for _ in EVENTS) + ') ORDER BY id', EVENTS):
                        try:
                            key = source + ':' + str(int(json.loads(row['details_json'])['template_id']))
                        except (KeyError, ValueError, TypeError):
                            continue
                        state = {'template_enabled': 'enabled', 'template_deleted': 'deleted'}.get(row['event_type'], 'disabled')
                        histories[key].append((row['created_at'], row['id'], state))
        except (OSError, sqlite3.Error):
            warnings.append(label + ' 启停历史暂不可读，缺失区间标为未知。')
            logging.getLogger(__name__).warning('Template history unavailable for %s', source, exc_info=True)
    return templates, histories, warnings


def enrich(report, actor, params, app, *, source_data=None, now=None):
    timeline = report.get('template_timeline')
    if timeline is None:
        return
    now = now or datetime.now(UTC)
    templates, histories, warnings = source_data if source_data is not None else read_sources(app)
    dates = timeline['dates']
    start, end = timestamp(dates[0]), timestamp(dates[-1]) + timedelta(days=1)
    rows = {(row['platform'], row['template']): dict(row) for row in timeline['rows']}
    # Add templates without any posts only where their own metadata establishes
    # visibility. Drama/account/language filters require matching publication evidence.
    publication_filter = params['search'] or any(params['filters'].get(k) for k in ('drama', 'channel', 'language', 'link_type'))
    if not publication_filter:
        for key, template in templates.items():
            if (template['platform'] not in params['platforms'] or not actor.get('tenant_key') or
                    template['tenant'] != actor['tenant_key'] or
                    (actor.get('role') != 'admin' and template['owner'] != actor.get('user_id')) or
                    (params['filters']['owner'] and template['owner'] not in params['filters']['owner']) or
                    (params['filters']['publish_template'] and key not in params['filters']['publish_template']) or
                    (timestamp(template['created']) and timestamp(template['created']) >= end)):
                continue
            rows.setdefault((template['platform'], key), dict(platform=template['platform'], template=key,
                            label=template['label'], counts=[0] * len(dates), sources=[]))
    result = []
    for (_, key), row in rows.items():
        template = templates.get(key)
        states = intervals(template['created'], histories.get(key, []), template['current_state'],
                           template['updated'], template['enabled_at'], start, end, now) if template else []
        row['intervals'] = states
        row['current_state'] = template['current_state'] if template else 'unknown' if ':' in key else 'not_applicable'
        row['history_status'] = ('partial' if any(item['state'] == 'unknown' for item in states) else 'available') if template else row['current_state']
        if template:
            row['label'] = template['label']
        sources = report['quality']['platforms'].get(row['platform'], {}).get('sources', {})
        selected = [value for site, value in sources.items() if not row['sources'] or row['platform'] + ':' + site in row['sources']]
        row['counts_partial'] = any(value.get('publication_status') != 'complete' for value in selected)
        publication_unavailable = bool(selected) and all(value.get('publications_available') is False for value in selected)
        first_day = report['meta'].get('range_start', dates[0])
        last_day = report['meta'].get('range_end', dates[-1])
        row['counts'] = [None if publication_unavailable or day < first_day or day > last_day else count
                         for day, count in zip(dates, row['counts'])]
        row['total'] = sum(count for count in row['counts'] if count is not None)
        row['enabled_hours'] = round(sum((timestamp(s['end']) - timestamp(s['start'])).total_seconds()
                                        for s in states if s['state'] == 'enabled') / 3600, 2)
        row.pop('sources', None)
        result.append(row)
    timeline.update(rows=sorted(result, key=lambda row: (-row['total'], row['platform'], row['template'])),
                    observed_at=now.isoformat(), warnings=warnings,
                    note='色条按启停记录展示，数字为当前筛选下按 UTC 发布日去重的成功发布数。暂停后完成的在途发布仍计入实际数量。')
