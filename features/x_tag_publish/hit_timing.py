"""Read the immutable Auto origin before allowing a future hit publication."""
from contextlib import closing
from datetime import datetime, timezone
import json
import sqlite3
import logging
import time


TARGET_POLICY = 'target_midnight_v1'
TIMING_POLICIES = {'template_release_time_v1', 'profile_one_to_one_release_minus_30m_v1'}
ORIGIN_SQL = """
    SELECT t.account_id,t.material_id,t.selection_json,t.scheduled_at_utc,
           t.schedule_policy,t.status AS task_status,t.unknown_outcome,
           r.status AS run_status,r.schedule_policy AS run_policy,
           CASE WHEN t.schedule_policy='target_midnight_v1' THEN r.blacklist_snapshot_json END AS snapshot
    FROM x_auto_task t JOIN x_auto_run r ON r.id=t.run_id WHERE t.id=?
"""


def origin_for_publisher(row):
    """Only the relevant immutable account slot crosses the broker boundary."""
    if not row:
        return None
    origin = dict(row)
    snapshot = origin.pop('snapshot', None)
    if origin['schedule_policy'] == TARGET_POLICY:
        try:
            slots = json.loads(snapshot)['target_random']['account_times']
            origin['account_slot'] = slots[str(origin['account_id'])]
        except (ValueError, KeyError, TypeError):
            origin['account_slot'] = None
    return origin


def _instant(value):
    if not isinstance(value, str):
        raise ValueError()
    parsed = datetime.fromisoformat(value[:-1]+'+00:00' if value.endswith('Z') else value)
    if parsed.utcoffset() is None:
        raise ValueError()
    return parsed.astimezone(timezone.utc)


def validated_due(origin, timing):
    """Mirror the reservation in XAutoStore. Never accept arbitrary later times."""
    from features.x_posts.service import XPostError
    try:
        due = _instant(timing['publish_at_utc'])
        stored = _instant(origin['scheduled_at_utc'])
        if origin.get('schedule_policy') == TARGET_POLICY or origin.get('run_policy') == TARGET_POLICY:
            if (origin.get('schedule_policy') != TARGET_POLICY or origin.get('run_policy') != TARGET_POLICY
                    or timing.get('policy') not in TIMING_POLICIES):
                raise ValueError()
            due = max(due, _instant(origin['account_slot']))
            if (origin['task_status'] not in {'reserved', 'preparing', 'ready', 'retry_wait', 'publishing', 'reconciling'}
                    or origin['unknown_outcome'] != 0 or origin['run_status'] == 'canceled'):
                raise XPostError('x_auto_hit_origin_invalid', '自动任务已结束或发布结果待核对', 409)
        if stored != due:
            raise ValueError()
        return due
    except (KeyError, TypeError, ValueError, OverflowError, AttributeError):
        raise XPostError('x_auto_hit_timing_invalid', '预约时间与冻结任务不一致', 409) from None


_origin_reader = None


def install_origin_broker(token):
    """The publisher cannot open the Auto owner's private WAL database."""
    from .transport import rpc
    global _origin_reader
    def read(task_id):
        return rpc('http://127.0.0.1:8898', '/internal/x-tag/hit-origin', token,
                   payload={'task_id': task_id}, timeout=15)['origin']
    _origin_reader = read


def assert_due(auto_db, post_store, queue_id, now=None):
    from features.x_posts.service import XPostError
    # This is a pure SELECT before the native operation permit is recorded.
    # get_queue opens a fresh connection. Never retry the caller's operation.
    try:
        queue = post_store.get_queue(int(queue_id))
    except sqlite3.OperationalError as exc:
        if not any(reason in str(exc).lower() for reason in
                   ('locked', 'busy', 'disk i/o error', 'unable to open database file')):
            raise
        logging.getLogger(__name__).warning('retry queue read id=%s error=%s', int(queue_id),
                                            getattr(exc, 'sqlite_errorname', 'OperationalError'))
        time.sleep(0.25)
        queue = post_store.get_queue(int(queue_id))
    if not queue.get('manual_run_id'):
        return
    # Use the immutable external-task key too: queue creation precedes the
    # Auto execution_queue_id update, so that update is not an admission gate.
    with closing(sqlite3.connect(str(post_store.db_path), timeout=5)) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute('SELECT trigger_source,external_task_key FROM x_post_manual_run WHERE id=?', (queue['manual_run_id'],)).fetchone()
        run = dict(row) if row else {}
    if run.get('trigger_source') != 'auto_template':
        return
    key = str(run.get('external_task_key') or '')
    if not key.startswith('x-auto-task-') or not key[12:].isdigit():
        raise XPostError('x_auto_hit_origin_invalid', '自动发布来源无效', 409)
    task_id = int(key[12:])
    if _origin_reader is not None:
        row = _origin_reader(task_id)
    else:
        with closing(sqlite3.connect(str(auto_db)+'?mode=ro', uri=True, timeout=5)) as conn:
            conn.row_factory = sqlite3.Row
            row = origin_for_publisher(conn.execute(ORIGIN_SQL, (task_id,)).fetchone())
    if row and row.get('run_status') == 'canceled':
        raise XPostError('x_auto_run_terminated', '本次运行已手动终止', 409)
    if not row:
        raise XPostError('x_auto_hit_origin_invalid', '自动发布来源不存在', 409)
    selection = json.loads(row['selection_json'] or '{}')
    timing = selection.get('hit_publish_timing')
    if not timing:
        return
    if str(row['account_id']) != str(queue['account_id']) or str(row['material_id']) != str(queue['material_id']):
        raise XPostError('x_auto_hit_origin_invalid', '自动发布来源与队列不一致', 409)
    due = validated_due(row, timing)
    if (now or datetime.now(timezone.utc)) < due:
        raise XPostError('x_auto_hit_not_due', '爆款发布尚未到预约时间', 409)
