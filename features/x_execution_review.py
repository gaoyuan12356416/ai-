"""Finish acknowledged executions without inventing a publication outcome.

Unknown writes retain native phases, material bindings and quarantines. The
auto executor stops polling the same stopped worker; GET readback can still
settle a later positive receipt. Elapsed time is never a closure condition.
"""
from datetime import datetime, timezone
import hashlib
import json
import sqlite3

from features.post_outcome_reconcile import Review, encode, one, rows, require, stopped_proof
from features.reconciled_failure_time import failure_event

TASK_REVIEW = 'x_auto_execution_ended_unknown'
LOG_REVIEW = 'x_post_execution_ended_unknown'
RUN_REVIEW = 'x_auto_run_outcome_review'
MESSAGE = '原发布执行已结束，发布结果未核实；已退出执行重试，保留防重记录并继续只读核查。'


def refresh_auto_run(db, run_id, stamp, *, use_task_times=False):
    children = rows(db, 'SELECT status,unknown_outcome,error_code,finished_at_utc FROM a.x_auto_task WHERE run_id=?', (run_id,))
    terminal = {'published', 'failed', 'skipped', 'no_candidate', 'canceled'}
    def ended_review(row):
        return row['status'] == 'failed' and row['unknown_outcome'] and row['error_code'] == TASK_REVIEW and row['finished_at_utc']
    active = any(r['status'] not in terminal or (r['unknown_outcome'] and not ended_review(r)) for r in children)
    review = any(ended_review(r) for r in children)
    failed = sum(r['status'] in {'failed', 'canceled'} for r in children)
    status = 'running' if active else 'failed' if failed == len(children) else 'partial_failed' if failed else 'completed'
    finished = stamp
    if use_task_times and not active and children:
        from features.reconciled_failure_time import instant
        ends = [instant(r['finished_at_utc']) for r in children]
        if all(ends):
            finished = max(ends).isoformat()
    db.execute("UPDATE a.x_auto_run SET status=?,updated_at=?,finished_at_utc=CASE WHEN ? THEN '' ELSE COALESCE(NULLIF(finished_at_utc,''),?) END,"
               "error_code=CASE WHEN ? THEN ? WHEN error_code=? THEN '' ELSE error_code END,"
               "error_message=CASE WHEN ? THEN ? WHEN error_code=? THEN '' ELSE error_message END WHERE id=? AND status<>'canceled'",
               (status, stamp, active, finished, review and not active, RUN_REVIEW, RUN_REVIEW,
                review and not active, MESSAGE, RUN_REVIEW, run_id))


def inspect(db, queue_id):
    q = one(db, 'SELECT * FROM x_post_queue WHERE id=?', (queue_id,))
    log = one(db, 'SELECT * FROM x_post_publish_log WHERE queue_id=?', (queue_id,))
    require(log['unknown_outcome'] and log['attempt_count'] > 0 and log['status'] in {'post_creating', 'repost_creating', 'failed'}
            and q['status'] in {'publishing', 'failed', 'needs_review'} and q['account_id'] == log['account_id'], 'native execution or identity changed')
    key = 'x:queue:' + str(queue_id)
    job, operations, proof = stopped_proof(db, key, 'x')
    require(str(job['source_id']) == str(queue_id), 'source identity changed')
    native = rows(db, 'SELECT operation_id,generation,operation,request_sha256 FROM pipeline_x_operation WHERE source_key=? ORDER BY operation_id', (key,))
    central = {r['operation_id']: r for r in operations}
    require(native and all(central.get(r['operation_id']) == r for r in native), 'native operation history differs')
    require(any(r['operation'] == 'x:POST:/2/tweets' or r['operation'].endswith('/retweets') for r in native), 'no post request; use no-post reconciliation')
    claims = rows(db, "SELECT queue_id,log_id,generation FROM pipeline_x_claim WHERE source_key=? AND stage='publish'", (key,))
    require(claims and all(r['queue_id'] == queue_id and r['log_id'] == log['id'] for r in claims)
            and any(r['generation'] == job['generation'] for r in claims), 'claim binding differs')
    event = failure_event(db, job)
    require(event is not None, 'original execution end time missing')
    if q['delivery_mode'] == 'direct':
        require(not log['x_post_id'] and not log['published_at'], 'known post requires positive reconciliation')
    elif q['delivery_mode'] == 'premium_relay_repost':
        relay = one(db, 'SELECT * FROM x_post_repost_ledger WHERE queue_id=?', (queue_id,))
        require(relay['source_post_id'] == log['x_post_id'] and relay['target_account_id'] == q['account_id']
                and not relay['repost_id'] and not relay['reposted_at'] and relay['status'] != 'reposted', 'target repost already confirmed or identity differs')
    else:
        raise Review('unsupported delivery mode')
    tasks = rows(db, 'SELECT * FROM a.x_auto_task WHERE execution_queue_id=?', (queue_id,))
    require(len(tasks) <= 1, 'multiple auto owners')
    for task in tasks:
        require(str(task['account_id']) == str(q['account_id']) and str(task['material_id']) == str(q['material_id'])
                and task['execution_run_id'] == q['manual_run_id'] and task['execution_log_id'] in (None, log['id'])
                and not task['publish_id'] and not task['publish_url'] and task['unknown_outcome']
                and task['status'] in {'retry_wait', 'unknown', 'reconciling', 'failed'}
                and not any(task[k] for k in ('claim_token', 'claim_worker', 'lease_expires_at_utc')), 'auto identity changed or claim still active')
    binding = dict(queue_id=queue_id, log_id=log['id'], account_id=q['account_id'], material_id=q['material_id'],
                   media_id=log['x_media_id'], source_post_id=log['x_post_id'], generation=job['generation'],
                   job_id=job['id'], operations=operations, short_url=log['short_url'], post_text=log['post_text'])
    proof.update(conclusion='execution_ended_outcome_unverified', stopped_at=event['recorded_at'], failure_event_id=event['id'],
                 fingerprint=hashlib.sha256(encode(binding).encode()).hexdigest(), original_error_code=job['error_code'],
                 queue_id=queue_id, log_id=log['id'], auto_task_ids=[t['id'] for t in tasks])
    return q, log, tasks, job, proof


def reconcile(db, *, apply=False, limit=100):
    result = dict(ended=[], review=[])
    ids = [r[0] for r in db.execute("SELECT l.queue_id FROM x_post_publish_log l JOIN d.pipeline_job j ON j.source_key='x:queue:'||l.queue_id AND j.stage='publish' WHERE l.unknown_outcome=1 AND j.status IN ('unknown','failed') ORDER BY l.queue_id")]
    if apply:
        db.execute('CREATE TABLE IF NOT EXISTS x_post_outcome_review(queue_id INTEGER PRIMARY KEY,fingerprint TEXT NOT NULL,proof_json TEXT NOT NULL,reviewed_at TEXT NOT NULL)')
    for queue_id in ids[:limit]:
        try:
            db.execute('BEGIN IMMEDIATE' if apply else 'BEGIN')
            q, log, tasks, job, proof = inspect(db, queue_id)
            existing = None
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='x_post_outcome_review'").fetchone():
                existing = db.execute('SELECT fingerprint FROM x_post_outcome_review WHERE queue_id=?', (queue_id,)).fetchone()
            if existing and existing[0] == proof['fingerprint'] and log['error_code'] == LOG_REVIEW and job['finished_at'] == proof['stopped_at'] and all(t['status'] == 'failed' and t['error_code'] == TASK_REVIEW and t['finished_at_utc'] for t in tasks):
                db.commit()
                continue
            if apply:
                stamp = datetime.now(timezone.utc).isoformat(timespec='seconds')
                # No queue reset, unknown-bit clearing or quarantine release.
                db.execute('UPDATE x_post_publish_log SET error_code=?,error_message=?,updated_at=? WHERE id=?', (LOG_REVIEW, MESSAGE, stamp, log['id']))
                for task in tasks:
                    db.execute("UPDATE a.x_auto_task SET status='failed',unknown_outcome=1,error_code=?,error_message=?,execution_log_id=?,claim_phase='',next_attempt_at_utc='',finished_at_utc=?,updated_at=? WHERE id=?", (TASK_REVIEW, MESSAGE, log['id'], proof['stopped_at'], stamp, task['id']))
                    db.execute("UPDATE a.x_auto_material_ledger SET last_task_status='failed',updated_at=? WHERE task_id=?", (stamp, task['id']))
                    refresh_auto_run(db, task['run_id'], stamp)
                db.execute('UPDATE d.pipeline_job SET finished_at=?,updated_at=? WHERE id=? AND generation=?', (proof['stopped_at'], stamp, job['id'], job['generation']))
                db.execute("INSERT INTO d.pipeline_event(job_id,event_type,details_json,created_at) VALUES(?,'x_execution_ended_unknown',?,?)", (job['id'], encode(proof), stamp))
                db.execute('INSERT OR REPLACE INTO x_post_outcome_review VALUES(?,?,?,?)', (queue_id, proof['fingerprint'], encode(proof), stamp))
            db.commit()
            result['ended'].append(proof)
        except (Review, sqlite3.Error, ValueError) as exc:
            db.rollback()
            result['review'].append(dict(queue_id=queue_id, reason=str(exc)[:160]))
    return result
