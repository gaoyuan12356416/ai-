"""Reflect rejected dispatch reservations in the existing publication ledger.

The bridge has no native claim to fail when reserve() rejects a cover or code.
Only a proven pre-upload rejection may expose the normal operator retry action.
"""
from contextlib import closing
import os
from pathlib import Path
import sqlite3

from features.drama_synthesis.core import utc_now


REJECTIONS = {
    'youtube_approved_cover_invalid':'上传前封面校验失败，视频未上传。',
    'youtube_shorts_code_mismatch':'追剧码与任务不一致，视频未上传，请核对后再重试。',
}
PENDING = """SELECT l.id, l.preparation_id, l.thumbnail_status FROM youtube_shorts_job j
  JOIN drama_youtube_publish l ON l.preparation_id=j.task_id AND l.channel_id=j.channel_id
   AND l.source_material_id=j.material_id AND l.content_id=j.content_id
  WHERE j.state='queued' AND l.workflow='reviewed_thumbnail' AND l.production_template='shorts_180_v1'
   AND l.status='queued' AND l.video_state='queued' AND l.reviewed_phase='upload'
   AND l.public_status='pending' AND l.unknown_outcome=0 AND l.video_attempt_count=0
   AND l.lease_owner='' AND l.lease_generation=0 AND l.pipeline_dispatch_key=''
   AND l.video_id='' AND l.resumable_session_uri='' AND l.next_byte=0 AND l.source_size=0"""


def dispatch_db():
    path = Path(os.environ.get('PIPELINE_DISPATCH_DB_PATH','/mnt/data-disk/pipeline-dispatch/dispatch.sqlite3'))
    return closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True,timeout=2))


def rejection(d,ledger_id):
    row = d.execute("""SELECT id,error_code FROM pipeline_job WHERE channel='youtube'
        AND stage='publish' AND family='publish' AND source_key=? AND source_id=?
        AND status='failed' AND external_intent=0 AND canonical_receipt='' AND hold_reason=''
        AND finished_at<>'' AND generation=1""",('youtube:publish:'+str(ledger_id),str(ledger_id))).fetchone()
    if not row or row[1] not in REJECTIONS:
        return None
    for table in ('pipeline_operation','pipeline_receipt','pipeline_publication','pipeline_resource','pipeline_legacy_resource'):
        if d.execute('SELECT 1 FROM '+table+' WHERE job_id=? LIMIT 1',(row[0],)).fetchone():
            return None
    return row[1]


def settle(c,d,ledger_id):
    """Caller holds the native write transaction. Never queue, retry, or release a slot."""
    task = c.execute(PENDING+' AND l.id=?',(ledger_id,)).fetchone()
    if not task:
        return False
    if c.execute("""SELECT 1 FROM drama_youtube_publish_event WHERE task_id=?
          AND NOT (phase='enqueue' AND outcome='accepted') LIMIT 1""",(ledger_id,)).fetchone():
        return False
    key = 'youtube:publish:'+str(ledger_id)
    for table in ('pipeline_youtube_claim','pipeline_youtube_operation','pipeline_youtube_checkpoint'):
        if c.execute('SELECT 1 FROM '+table+' WHERE source_key=? LIMIT 1',(key,)).fetchone():
            return False
    error = rejection(d,ledger_id)
    if not error:
        return False
    message = REJECTIONS[error]
    if error=='youtube_approved_cover_invalid' and task['thumbnail_status']=='skipped':
        message += '此 Short 使用自动选帧，请在原任务点「重试失败阶段」。'
    now = utc_now()
    c.execute("""UPDATE drama_youtube_publish SET status='failed',video_state='failed',
                 error_code=?,error_message=?,updated_at_utc=? WHERE id=?""",(error,message,now,ledger_id))
    c.execute("""INSERT INTO drama_youtube_publish_event(task_id,phase,outcome,safe_detail,created_at_utc)
                 VALUES(?,'preflight','failed',?,?)""",(ledger_id,error,now))
    return True


def reconcile(w):
    if os.environ.get('PIPELINE_YOUTUBE_DISPATCH_ENABLED')!='1':
        return
    with w.db() as c:
        candidates = c.execute(PENDING).fetchall()
    if not candidates:
        return
    with dispatch_db() as d:
        for row in candidates:
            if rejection(d,row['id']):
                with w.db(True) as c:
                    settle(c,d,row['id'])
