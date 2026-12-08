"""Converge stopped FB/X jobs from original receipts; never contact a publisher.

An elapsed lease is not evidence. Only acknowledged terminal executions whose
complete operation history proves no post request are eligible. True external
write uncertainty stays with the existing platform readback workers.
"""
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3


MEDIA = re.compile(r"x:POST:/2/media/upload/(?:initialize|[0-9]+/(?:append|finalize))|x:GET:/2/media/upload(?:\?media_id=[0-9]+)?")
MESSAGE = "原执行回执与操作记录已核实：任务在创建帖子前失败，未发布。"


class Review(ValueError):
    pass


def require(condition, reason):
    if not condition:
        raise Review(reason)


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def rows(db, sql, args=()):
    return [dict(r) for r in db.execute(sql, args)]


def one(db, sql, args=()):
    result = rows(db, sql, args)
    require(len(result) == 1, 'original record missing or ambiguous')
    return result[0]


def connect(native, dispatch, auto=None, *, apply=False):
    def uri(path):
        return Path(path).resolve(strict=True).as_uri() + ('?mode=rw' if apply else '?mode=ro')
    db = sqlite3.connect(uri(native), uri=True, timeout=3, isolation_level=None)
    db.row_factory = sqlite3.Row
    db.execute('ATTACH DATABASE ? AS d', (uri(dispatch),))
    if auto:
        db.execute('ATTACH DATABASE ? AS a', (uri(auto),))
    # Preserve ownership of SQLite sidecars when a root timer opens a lane DB.
    if apply and hasattr(os, 'geteuid') and os.geteuid() == 0:
        for path in (native, dispatch, auto):
            if not path:
                continue
            owner = Path(path).stat()
            for suffix in ('-shm', '-wal'):
                try:
                    os.chown(str(path) + suffix, owner.st_uid, owner.st_gid)
                    os.chmod(str(path) + suffix, owner.st_mode & 0o777)
                except FileNotFoundError:
                    pass
    if not apply:
        db.execute('PRAGMA query_only=ON')
    else:
        # Production EXPLAIN showed a full delivery-ledger scan for each task.
        db.execute('CREATE INDEX IF NOT EXISTS d.post_outcome_delivery_claim ON pipeline_delivery(job_id,generation,claim_hash)')
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='pipeline_x_operation'").fetchone():
            db.execute('CREATE INDEX IF NOT EXISTS post_outcome_x_operation_source ON pipeline_x_operation(source_key,generation)')
    return db


def stopped_proof(db, key, channel):
    job = one(db, "SELECT * FROM d.pipeline_job WHERE source_key=? AND stage='publish'", (key,))
    require(job['status'] in {'failed', 'unknown'} and job['channel'] == channel,
            'original execution is still active or changed identity')
    hist = rows(db, 'SELECT * FROM d.pipeline_claim_history WHERE job_id=?', (job['id'],))
    require(any(r['generation'] == job['generation'] and r['node_id'] == job['node_id']
                and r['claim_hash'] == job['claim_hash'] for r in hist), 'claim identity mismatch')
    accepted = []
    for r in rows(db, 'SELECT * FROM d.pipeline_delivery WHERE job_id=? AND generation=? AND claim_hash=?',
                  (job['id'], job['generation'], job['claim_hash'])):
        response = json.loads(r['response_json'])
        if response.get('accepted') is True and response.get('status') in {'failed', 'unknown'}:
            accepted.append(dict(delivery_id=r['delivery_id'], request_sha256=r['request_sha256'],
                                 status=response['status']))
    require(accepted, 'latest execution has no acknowledged terminal failure')
    require(not db.execute('SELECT 1 FROM d.pipeline_publication WHERE source_key=?', (key,)).fetchone()
            and not db.execute('SELECT 1 FROM d.pipeline_receipt WHERE job_id=?', (job['id'],)).fetchone(),
            'publication receipt exists')
    operations = rows(db, 'SELECT operation_id,generation,operation,request_sha256 FROM d.pipeline_operation WHERE job_id=? ORDER BY operation_id', (job['id'],))
    proof = dict(source_key=key, job_id=job['id'], generation=job['generation'], terminal_deliveries=accepted,
                 operations_sha256=hashlib.sha256(encode(operations).encode()).hexdigest())
    return job, operations, proof


def inspect_fb(db, task_id):
    task = one(db, 'SELECT * FROM fb_auto_task WHERE id=?', (task_id,))
    require(task['status'] in {'running', 'unknown', 'failed'} and not task['graph_post_id'], 'native FB phase changed')
    key = 'fb:auto:' + str(task_id)
    job, operations, proof = stopped_proof(db, key, 'fb')
    require(str(job['source_id']) == str(task_id), 'FB source identity mismatch')
    # No-operation is intentionally stronger than an error-code inference.
    require(not operations and not job['external_intent'], 'FB write intent needs original receipt or platform readback')
    require(not db.execute('SELECT 1 FROM pipeline_fb_operation WHERE source_key=?', (key,)).fetchone()
            and not db.execute('SELECT 1 FROM fb_auto_publish_attempt WHERE task_id=?', (task_id,)).fetchone(),
            'FB native write history exists')
    ledger = rows(db, 'SELECT * FROM fb_auto_publish_ledger WHERE task_id=?', (task_id,))
    require(all(not r['graph_post_id'] and not r['definite_attempts'] and r['status'] != 'published' for r in ledger),
            'FB publication ledger contradicts no-write proof')
    claims = rows(db, "SELECT * FROM pipeline_fb_claim WHERE source_key=? AND stage='publish'", (key,))
    require(all(not r['receipt_json'] or json.loads(r['receipt_json']) in ({}, None) for r in claims), 'FB native receipt needs review')
    proof.update(conclusion='failed_before_publish_operation', original_error_code=task.get('error_code'))
    return task, job, proof


def inspect_x(db, queue_id):
    q = one(db, 'SELECT * FROM x_post_queue WHERE id=?', (queue_id,))
    log = one(db, 'SELECT * FROM x_post_publish_log WHERE queue_id=?', (queue_id,))
    # x_media_uploaded advances the native UI phase before the worker obtains
    # authorization for POST /2/tweets. A stopped worker can therefore leave
    # post_creating without ever sending that request. The complete operation
    # and acknowledged-stop proofs below, not this phase label, decide safety.
    require(q['delivery_mode'] == 'direct' and q['status'] in {'queued', 'failed', 'needs_review', 'publishing'}
            and log['status'] in {'failed', 'reserved', 'post_creating'} and log['attempt_count'] > 0
            and str(q['account_id']) == str(log['account_id'])
            and not any(log[k] for k in ('x_post_id', 'x_post_url', 'published_at')),
            'native X phase or identity requires review')
    key = 'x:queue:' + str(queue_id)
    job, operations, proof = stopped_proof(db, key, 'x')
    require(str(job['source_id']) == str(queue_id), 'X source identity mismatch')
    require(not db.execute('SELECT 1 FROM x_post_repost_ledger WHERE queue_id=?', (queue_id,)).fetchone(),
            'repost evidence exists')
    native = rows(db, 'SELECT operation_id,generation,operation,request_sha256 FROM pipeline_x_operation WHERE source_key=? ORDER BY operation_id', (key,))
    central = {r['operation_id']: r for r in operations}
    require(native and operations and all(MEDIA.fullmatch(r['operation']) for r in native + operations)
            and all(central.get(r['operation_id']) == r for r in native)
            and any(r['operation'].endswith('/initialize') for r in native),
            'operation history does not prove media-only failure')
    claims = rows(db, "SELECT generation,queue_id,log_id FROM pipeline_x_claim WHERE source_key=? AND stage='publish'", (key,))
    require(claims and all(r['queue_id'] == queue_id and r['log_id'] == log['id'] for r in claims)
            and any(r['generation'] == job['generation'] for r in claims), 'native X claim binding differs')
    allowed = {'x_preflight', 'x_media_initialized', 'x_media_uploaded', 'x_media_ready'}
    native_phases = {r[0] for r in db.execute('SELECT phase FROM pipeline_x_checkpoint WHERE source_key=?', (key,))}
    remote_phases = {r[0] for r in db.execute('SELECT phase FROM d.pipeline_checkpoint WHERE job_id=?', (job['id'],))}
    require(native_phases <= allowed and remote_phases <= allowed, 'a later X checkpoint exists')
    tasks = rows(db, 'SELECT * FROM a.x_auto_task WHERE execution_queue_id=?', (queue_id,))
    require(len(tasks) <= 1, 'multiple auto tasks own queue')
    for task in tasks:
        require(str(task['account_id']) == str(q['account_id']) and str(task['material_id']) == str(q['material_id'])
                and task['execution_run_id'] == q['manual_run_id'] and task['execution_log_id'] in (None, log['id'])
                and not task['publish_id'] and not task['publish_url']
                and not any(task[k] for k in ('claim_token', 'claim_worker', 'lease_expires_at_utc')),
                'auto task identity changed or claim still active')
        require(task['status'] in {'unknown', 'failed', 'ready', 'retry_wait', 'reconciling'}, 'auto task changed phase')
    proof.update(conclusion='media_failed_before_post', native_operations=len(native), central_operations=len(operations),
                 create_post_operations=0, native_sha256=hashlib.sha256(encode(native).encode()).hexdigest())
    return q, log, tasks, job, proof


def finish_dispatch(db, job, proof, stamp):
    from features.reconciled_failure_time import annotate
    occurred = annotate(db, job, proof, stamp)
    stored = encode(proof)
    db.execute("UPDATE d.pipeline_job SET status='failed',source_status='failed',error_message=?,canonical_receipt=?,updated_at=?,finished_at=? WHERE id=? AND generation=?",
               (MESSAGE, stored, stamp, occurred or job['finished_at'] or stamp, job['id'], job['generation']))
    db.execute('DELETE FROM d.pipeline_resource WHERE job_id=? AND generation=? AND quarantined=1 AND legacy=0', (job['id'], job['generation']))
    db.execute("INSERT INTO d.pipeline_event(job_id,event_type,details_json,created_at) VALUES(?,'no_post_outcome_reconciled',?,?)", (job['id'], stored, stamp))


def sync_x_run(db, q, stamp):
    links = [(field, table) for field, table in [('run_id', 'x_post_daily_run'), ('catchup_run_id', 'x_post_catchup_run'),
             ('schedule_run_id', 'x_post_schedule_run'), ('manual_run_id', 'x_post_manual_run')] if q[field] is not None]
    require(len(links) <= 1, 'multiple X parent runs')
    if not links:
        return
    field, table = links[0]
    run = one(db, 'SELECT * FROM ' + table + ' WHERE id=?', (q[field],))
    logs = rows(db, 'SELECT q.status AS queue_status,l.status,l.unknown_outcome,l.attempt_count,l.error_code FROM x_post_queue q LEFT JOIN x_post_publish_log l ON l.queue_id=q.id WHERE q.' + field + '=?', (q[field],))
    published = sum(r['status'] == 'published' for r in logs)
    failed = sum(r['status'] == 'failed' and not r['unknown_outcome'] for r in logs)
    if table == 'x_post_manual_run':
        failed += db.execute('SELECT COUNT(*) FROM x_post_manual_preflight_failure WHERE manual_run_id=?', (q[field],)).fetchone()[0]
    unknown = sum(bool(r['unknown_outcome']) or r['status'] in {'post_creating', 'repost_creating'} for r in logs)
    skipped = sum(r['queue_status'] in {'cancelled', 'canceled', 'skipped'} and not r['attempt_count'] and not r['status'] for r in logs)
    if unknown:
        status = 'needs_review'
    elif any(r['error_code'] == 'x_post_rate_limited' for r in logs):
        status = 'stopped'
    elif skipped == run['expected_count'] and table == 'x_post_manual_run':
        status = 'failed_preflight'
    elif published + failed + skipped >= run['expected_count']:
        status = 'completed' if published == run['expected_count'] else 'completed_with_errors'
    else:
        status = 'running' if any(r['attempt_count'] or r['queue_status'] == 'publishing' for r in logs) else 'queued'
    finished = stamp if status in {'completed', 'completed_with_errors', 'needs_review', 'stopped', 'failed_preflight'} else ''
    db.execute('UPDATE ' + table + ' SET status=?,queued_count=?,published_count=?,failed_count=?,unknown_count=?,finished_at=?,updated_at=? WHERE id=?',
               (status, len(logs), published, failed, unknown, finished, stamp, q[field]))


def project(db, lane, identity):
    stamp = datetime.now(timezone.utc).isoformat(timespec='milliseconds')
    if lane == 'fb':
        task, job, proof = inspect_fb(db, identity)
        db.execute("UPDATE fb_auto_task SET status='failed',unknown_outcome=0,lease_owner='',lease_expires_at_utc='',error_code='fb_failed_before_publish',error_message=?,completed_at_utc=?,next_reconcile_at_utc='' WHERE id=?", (MESSAGE, stamp, identity))
        db.execute("UPDATE fb_auto_publish_ledger SET status='failed',unknown_outcome=0,error_code='fb_failed_before_publish',updated_at_utc=? WHERE task_id=?", (stamp, identity))
        states = {r[0] for r in db.execute('SELECT status FROM fb_auto_task WHERE run_id=?', (task['run_id'],))}
        waiting = db.execute('SELECT 1 FROM fb_auto_mobo_wait WHERE run_id=? LIMIT 1', (task['run_id'],)).fetchone()
        if states & {'planned', 'preparing', 'ready', 'queued', 'running'} or waiting:
            status = 'running'
        elif states & {'unknown', 'submitted'}:
            status = 'attention_required'
        elif states & {'failed', 'failed_without_retry'}:
            status = 'partial_failed' if states & {'published', 'skipped'} else 'failed'
        else:
            status = 'completed'
        db.execute('UPDATE fb_auto_run SET status=?,completed_at_utc=? WHERE id=?', (status, '' if status == 'running' else stamp, task['run_id']))
    else:
        q, log, tasks, job, proof = inspect_x(db, identity)
        db.execute("UPDATE x_post_queue SET status='failed',updated_at=? WHERE id=?", (stamp, identity))
        db.execute("UPDATE x_post_publish_log SET status='failed',unknown_outcome=0,error_message=?,updated_at=? WHERE id=?", (MESSAGE, stamp, log['id']))
        sync_x_run(db, q, stamp)
        for task in tasks:
            db.execute("UPDATE a.x_auto_task SET status='failed',unknown_outcome=0,error_code=?,error_message=?,execution_log_id=?,claim_phase='',next_attempt_at_utc='',updated_at=?,finished_at_utc=COALESCE(NULLIF(finished_at_utc,''),?) WHERE id=?", (log['error_code'], MESSAGE, log['id'], stamp, stamp, task['id']))
            db.execute("UPDATE a.x_auto_material_ledger SET last_task_status='failed',updated_at=? WHERE task_id=?", (stamp, task['id']))
            children = rows(db, 'SELECT status,unknown_outcome FROM a.x_auto_task WHERE run_id=?', (task['run_id'],))
            terminal = {'published', 'failed', 'skipped', 'no_candidate', 'canceled'}
            failed = sum(r['status'] in {'failed', 'canceled'} for r in children)
            status = 'running' if any(r['unknown_outcome'] or r['status'] not in terminal for r in children) else 'failed' if failed == len(children) else 'partial_failed' if failed else 'completed'
            db.execute("UPDATE a.x_auto_run SET status=?,updated_at=?,finished_at_utc=? WHERE id=? AND status<>'canceled'", (status, stamp, '' if status == 'running' else stamp, task['run_id']))
    finish_dispatch(db, job, proof, stamp)
    return proof


def candidates(db, lane):
    if lane == 'fb':
        return [r[0] for r in db.execute("SELECT t.id FROM fb_auto_task t JOIN d.pipeline_job j ON j.source_key='fb:auto:'||t.id AND j.stage='publish' WHERE (t.status IN ('unknown','running') OR (t.status='failed' AND j.status='unknown')) AND j.status IN ('unknown','failed') ORDER BY t.id")]
    # Attached WAL databases can finish a commit separately after a power loss.
    # Include projection disagreements so replay converges without any post retry.
    return [r[0] for r in db.execute("""SELECT l.queue_id FROM x_post_publish_log l
        JOIN d.pipeline_job j ON j.source_key='x:queue:'||l.queue_id AND j.stage='publish'
        WHERE j.status IN ('unknown','failed') AND (l.unknown_outcome=1
            OR (j.status='unknown' AND l.status='failed')
            OR (l.status='failed' AND EXISTS(SELECT 1 FROM a.x_auto_task t WHERE t.execution_queue_id=l.queue_id
                AND (t.unknown_outcome=1 OR t.status IN ('unknown','ready','retry_wait','reconciling')))))
        ORDER BY l.queue_id""")]


def reconcile(db, lane, *, apply=False, limit=100, cursor=0):
    ids = candidates(db, lane)
    ordered = [i for i in ids if i > cursor] + [i for i in ids if i <= cursor]
    result = dict(lane=lane, applied=apply, candidates=len(ids), resolved=[], review=[], cursor=cursor,
                  checked_at_utc=datetime.now(timezone.utc).isoformat(timespec='seconds'))
    for identity in ordered[:limit]:
        result['cursor'] = identity
        try:
            db.execute('BEGIN IMMEDIATE' if apply else 'BEGIN')
            if apply:
                proof = project(db, lane, identity)
            else:
                proof = (inspect_fb(db, identity) if lane == 'fb' else inspect_x(db, identity))[-1]
            db.commit()
            result['resolved'].append(dict(id=identity, **proof))
        except (Review, sqlite3.Error, ValueError) as exc:
            db.rollback()
            result['review'].append(dict(id=identity, reason=str(exc)[:160]))
        except BaseException:
            db.rollback()
            raise
    return result
