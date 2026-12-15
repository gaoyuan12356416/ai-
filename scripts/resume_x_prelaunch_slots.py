"""One-time handover of today's never-bound DW slots. Dry run unless a plan digest is supplied."""
import argparse
from collections import Counter
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from features.social_random_schedule import POLICY as RANDOM
from features.x_auto_posts.core import XAutoPostStore
from features.x_tag_publish.release_coverage import NEW_ACCOUNT_TEMPLATE_ID, POLICY

CST = timezone(timedelta(hours=8))
ROOT = Path('/mnt/data-disk/x-tag-publisher')
AUTO = ROOT / 'auto/x-auto-post.sqlite3'
POSTS = ROOT / 'posts.sqlite3'
GRANTS = ROOT.parent / 'x-material-effects/reuse.sqlite3'


def connect(file, mode='ro'):
    db = sqlite3.connect(file.resolve(strict=True).as_uri()+'?mode='+mode, uri=True, timeout=6)
    db.row_factory = sqlite3.Row
    return db


def candidates(db, run_id, day, version):
    run = db.execute("""
        SELECT r.* FROM x_auto_run r
        JOIN x_auto_template m ON m.id=r.template_id AND m.current_version=r.template_version
        JOIN x_auto_template_version v ON v.template_id=m.id AND v.version=m.current_version
        WHERE r.id=? AND r.shanghai_date=? AND r.template_id=? AND r.template_version=?
          AND r.trigger_type='auto' AND r.status='running' AND r.schedule_policy=?
          AND m.enabled=1 AND m.deleted_at_utc='' AND v.confirmed=1 AND v.config_sha256=r.config_sha256
        """, (run_id, day.isoformat(), NEW_ACCOUNT_TEMPLATE_ID, version, RANDOM)).fetchone()
    if not run:
        raise RuntimeError('run no longer active or has changed')
    snapshot = json.loads(run['blacklist_snapshot_json'])
    plan = snapshot['release_inventory']
    if (plan['policy'] != POLICY or datetime.fromtimestamp(plan['anchor'], CST) !=
            datetime.combine(day, datetime.min.time(), CST) or
            any(snapshot.get(k) for k in ('candidate_pool', 'hit_drama_publish', 'hit_material_publish'))):
        raise RuntimeError('unexpected original window')
    return db.execute("""
        SELECT t.id,t.run_id,t.account_id,t.language,t.finished_at_utc,t.scheduled_at_utc
        FROM x_auto_task t JOIN social_random_slot s ON s.native_kind='x_auto_task'
          AND s.native_id=t.id AND s.target_id=t.account_id AND s.local_date=? AND s.ordinal=?
          AND s.source_key='x:auto:'||t.template_id
          AND julianday(s.planned_at)=julianday(t.scheduled_at_utc)
        WHERE t.run_id=? AND t.template_id=? AND t.template_version=? AND t.schedule_policy=?
          AND t.trigger_priority=1 AND t.status='no_candidate' AND t.error_code='x_auto_no_eligible_material'
          AND t.material_id='' AND t.content_id='' AND t.series_code='' AND t.selection_json='{}'
          AND t.claim_token='' AND t.claim_phase='' AND t.claim_worker='' AND t.lease_expires_at_utc=''
          AND t.execution_run_id IS NULL AND t.execution_queue_id IS NULL AND t.execution_log_id IS NULL
          AND t.reserved_at_utc='' AND t.bridged_at_utc='' AND t.published_at_utc=''
          AND t.publish_id='' AND t.publish_url='' AND t.unknown_outcome=0 AND t.language<>''
          AND t.preparation_attempt_count=0 AND t.publish_attempt_count=0
          AND NOT EXISTS (SELECT 1 FROM x_auto_material_ledger WHERE task_id=t.id)
          AND NOT EXISTS (SELECT 1 FROM x_auto_batch_material_account WHERE run_id=t.run_id AND account_id=t.account_id)
          AND NOT EXISTS (SELECT 1 FROM x_tag_task_activity WHERE task_id=t.id)
          AND NOT EXISTS (SELECT 1 FROM x_tag_task_wait WHERE task_id=t.id)
          AND NOT EXISTS (SELECT 1 FROM pipeline_canonical_hold WHERE source_key='x:auto:'||t.id)
          AND NOT EXISTS (SELECT 1 FROM pipeline_backlog_disposition WHERE source_key='x:auto:'||t.id)
          AND NOT EXISTS (SELECT 1 FROM x_auto_event WHERE task_id=t.id AND event_type NOT IN
            ('task_created','task_claimed_selection','task_x_no_candidate','task_x_transient_failure'))
        ORDER BY t.language,t.id
        """, (day.isoformat(), snapshot['target_random']['ordinal'], run_id,
              NEW_ACCOUNT_TEMPLATE_ID, version, RANDOM)).fetchall()


def resume(db, posts, grants, args):
    db.execute('BEGIN IMMEDIATE' if args.apply else 'BEGIN')
    rows = [t for run in sorted(set(args.runs)) for t in candidates(db, run, args.day, args.version)]
    keys = {t['id'] for t in rows}
    if len(keys) != len(rows):
        raise RuntimeError('ambiguous slot')
    if rows:
        params = ','.join('?' for _ in keys)
        if (posts.execute('SELECT 1 FROM x_post_manual_run WHERE external_task_key IN ('+params+') LIMIT 1',
                          ['x-auto-task-'+str(i) for i in keys]).fetchone() or
                grants.execute("SELECT 1 FROM grants WHERE lane='tag' AND task_id IN ("+params+") LIMIT 1",
                               tuple(keys)).fetchone()):
            raise RuntimeError('external execution or grant already exists')
    digest = hashlib.sha256(json.dumps([tuple(t) for t in rows]).encode()).hexdigest()
    now = datetime.now(timezone.utc).replace(microsecond=0)
    if args.day != now.astimezone(CST).date():
        raise RuntimeError('only today is eligible')
    if args.apply:
        if args.apply != digest or (now+timedelta(minutes=12)).astimezone(CST).date() != args.day:
            raise RuntimeError('review the current plan and time window')
        for i, t in enumerate(rows):
            retry = (now+timedelta(seconds=30+60*(i % 12))).isoformat()
            changed = db.execute("""
                UPDATE x_auto_task SET status='retry_wait',claim_phase='selection',next_attempt_at_utc=?,
                  finished_at_utc='',updated_at=?,error_code='x_dw_prelaunch_wait',
                  error_message='保留原频道名额，等待同语种新剧上线前补选'
                WHERE id=? AND status='no_candidate'
                """, (retry, now.isoformat(), t['id']))
            if changed.rowcount != 1:
                raise RuntimeError('slot changed')
            XAutoPostStore._event(db, event_type='x_dw_prelaunch_slot_resumed', created_at=now.isoformat(),
                                  run_id=t['run_id'], task_id=t['id'], from_status='no_candidate',
                                  to_status='retry_wait', message='原名额恢复上线前补选',
                                  details=dict(previous_finished_at=t['finished_at_utc'], retry_at=retry, plan=digest))
        db.commit()
    print(json.dumps(dict(slots=len(rows), accounts=len({t['account_id'] for t in rows}),
                          by_run=Counter(t['run_id'] for t in rows), languages=Counter(t['language'] for t in rows),
                          digest=digest, applied=bool(args.apply))))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db', type=Path, default=AUTO)
    parser.add_argument('--day', type=date.fromisoformat, required=True)
    parser.add_argument('--version', type=int, required=True)
    parser.add_argument('--runs', type=int, nargs='+', required=True)
    parser.add_argument('--apply', metavar='REVIEWED_DIGEST')
    args = parser.parse_args()
    with closing(connect(args.db, 'rw' if args.apply else 'ro')) as db, closing(connect(POSTS)) as posts, closing(connect(GRANTS)) as grants:
        resume(db, posts, grants, args)
