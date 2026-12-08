"""End explicitly unavailable X targets before execution, using native gate facts.

The media gate retries all errors, including suspended/disabled accounts. Those
two explicit eligibility outcomes are exclusions, not missing publish receipts.
No POST, preparation claim, log, resource lease or publication may exist here.
"""
from datetime import datetime, timezone
import json
import sqlite3

from .post_outcome_reconcile import rows, one, require, Review, encode, sync_x_run


ERRORS = {'x_account_suspended', 'x_account_disabled'}
MESSAGE = '发布前已确认账号被暂停或停用，本目标已跳过，未发起发布。'
DDL = '''CREATE TABLE IF NOT EXISTS post_preflight_exclusion(
    queue_id INTEGER PRIMARY KEY, source_key TEXT NOT NULL, reason TEXT NOT NULL,
    proof TEXT NOT NULL, settled_at TEXT NOT NULL)'''


def exists(db, name):
    return bool(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone())


def inspect(db, qid):
    q = one(db, 'SELECT * FROM x_post_queue WHERE id=?', (qid,))
    key = 'x:queue:' + str(qid)
    previous = rows(db, 'SELECT * FROM post_preflight_exclusion WHERE queue_id=?', (qid,)) if exists(db, 'post_preflight_exclusion') else []
    gate = one(db, 'SELECT * FROM d.pipeline_media_gate WHERE source_key=?', (key,))
    require(q['status'] == 'queued' or (previous and q['status'] == 'cancelled'), 'queue is already executing or changed phase')
    if previous:
        proof = json.loads(previous[0]['proof'])
        code = previous[0]['reason']
        require(previous[0]['source_key'] == key and str(proof['account_id']) == str(q['account_id'])
                and str(proof['material_id']) == str(q['material_id']) and proof['ticket'] == gate['ticket'], 'saved exclusion identity differs')
    else:
        code = gate['error']
        require(gate['phase'] == 'pending' and code in ERRORS and gate['ticket'], 'no explicit terminal account precheck')
        proof = dict(source_key=key, queue_id=qid, account_id=q['account_id'], material_id=q['material_id'],
                     ticket=gate['ticket'], error_code=code, decision=gate['decision'], conclusion='excluded_before_publish')
    require(code in ERRORS, 'not a supported permanent account outcome')
    require(not db.execute('SELECT 1 FROM x_post_publish_log WHERE queue_id=?', (qid,)).fetchone()
            and not db.execute('SELECT 1 FROM x_post_repost_ledger WHERE queue_id=?', (qid,)).fetchone(), 'native execution or receipt exists')
    for table in ('pipeline_x_claim', 'pipeline_x_operation', 'pipeline_canonical_hold'):
        require(not db.execute('SELECT 1 FROM '+table+' WHERE source_key=?', (key,)).fetchone(), 'native claim, operation or hold exists')
    if exists(db, 'x_post_random_template_preparation'):
        require(not db.execute('SELECT 1 FROM x_post_random_template_preparation WHERE queue_id=?', (qid,)).fetchone(), 'preparation already exists')
    decisions = rows(db, 'SELECT * FROM pipeline_native_media_decision WHERE source_key=?', (key,))
    require(not decisions or (previous and all(r['decision_id'] == gate['ticket'] and r['status'] == 'skipped' and r['reason'] == code for r in decisions)),
            'native media decision already applied')
    jobs = rows(db, 'SELECT * FROM d.pipeline_job WHERE source_key=?', (key,))
    require(jobs and any(j['stage'] == 'prepare' for j in jobs), 'original preparation job missing')
    for job in jobs:
        require(job['channel'] == 'x' and job['family'] == 'queue' and str(job['source_id']) == str(qid)
                and job['generation'] == 0 and not job['external_intent'] and not job['node_id']
                and (job['status'] in {'queued', 'ready'} or (previous and job['status'] == 'completed' and job['source_status'] in {'skipped', 'cancelled', 'canceled'})),
                'dispatch already claimed or changed identity')
        for table in ('pipeline_operation', 'pipeline_claim_history', 'pipeline_receipt', 'pipeline_resource', 'pipeline_cloud_intent'):
            require(not db.execute('SELECT 1 FROM d.'+table+' WHERE job_id=?', (job['id'],)).fetchone(), 'dispatch execution, receipt or resource exists')
    require(not db.execute('SELECT 1 FROM d.pipeline_publication WHERE source_key=?', (key,)).fetchone(), 'publication exists')
    tasks = rows(db, 'SELECT * FROM a.x_auto_task WHERE execution_queue_id=?', (qid,))
    require(len(tasks) <= 1, 'multiple auto owners')
    for task in tasks:
        require(str(task['account_id']) == str(q['account_id']) and str(task['material_id']) == str(q['material_id'])
                and task['execution_run_id'] == q['manual_run_id'] and not task['execution_log_id']
                and not any(task[k] for k in ('publish_id', 'publish_url', 'unknown_outcome', 'publish_attempt_count',
                                             'claim_token', 'claim_worker', 'lease_expires_at_utc')),
                'auto identity, attempt or active claim differs')
        require(task['status'] in {'ready', 'retry_wait', 'reconciling', 'skipped'}, 'auto task changed phase')
        parent = one(db, 'SELECT * FROM x_post_manual_run WHERE id=?', (q['manual_run_id'],))
        require(parent['trigger_source'] == 'auto_template' and parent['external_task_key'] == 'x-auto-task-'+str(task['id']), 'auto/manual binding differs')
    proof['job_ids'] = [j['id'] for j in jobs]
    return q, tasks, jobs, gate, proof, bool(previous)


def project(db, qid):
    q, tasks, jobs, gate, proof, previous = inspect(db, qid)
    key, code = proof['source_key'], proof['error_code']
    stamp = datetime.now(timezone.utc).isoformat(timespec='milliseconds')
    db.execute("UPDATE x_post_queue SET status='cancelled',updated_at=? WHERE id=?", (stamp, qid))
    sync_x_run(db, q, stamp)
    if q['manual_run_id']:
        db.execute("UPDATE x_post_manual_run SET error_code=?,error_message=? WHERE id=? AND status='failed_preflight'", (code, MESSAGE, q['manual_run_id']))
    decision = json.loads(gate['decision'])
    db.execute('''INSERT INTO pipeline_native_media_decision VALUES(?,?,?,?,?,?,?,?,?)
                  ON CONFLICT(source_key) DO NOTHING''',
               (key, gate['ticket'], decision['kind'], decision['source_identity'], decision.get('producer_source_key') or '',
                '{}', gate['publish_at'], 'skipped', code))
    for task in tasks:
        db.execute("""UPDATE a.x_auto_task SET status='skipped',unknown_outcome=0,error_code=?,error_message=?,claim_phase='',
                   next_attempt_at_utc='',finished_at_utc=?,updated_at=? WHERE id=?""", (code, MESSAGE, stamp, stamp, task['id']))
        db.execute("UPDATE a.x_auto_material_ledger SET last_task_status='skipped',updated_at=? WHERE task_id=?", (stamp, task['id']))
        if not previous:
            db.execute("""INSERT INTO a.x_auto_event(run_id,task_id,event_type,from_status,to_status,message,details_json,created_at)
                      VALUES(?,?,'prepublish_account_excluded',?,'skipped',?,?,?)""", (task['run_id'], task['id'], task['status'], MESSAGE, encode(proof), stamp))
        children = rows(db, 'SELECT status,unknown_outcome FROM a.x_auto_task WHERE run_id=?', (task['run_id'],))
        failures = sum(r['status'] in {'failed', 'canceled'} for r in children)
        running = any(r['unknown_outcome'] or r['status'] not in {'published', 'failed', 'skipped', 'no_candidate', 'canceled'} for r in children)
        status = 'running' if running else 'failed' if failures == len(children) else 'partial_failed' if failures else 'completed'
        db.execute("UPDATE a.x_auto_run SET status=?,updated_at=?,finished_at_utc=? WHERE id=? AND status<>'canceled'", (status, stamp, '' if running else stamp, task['run_id']))
    # Native media RPC rechecks its queue under BEGIN IMMEDIATE before applying.
    # Saving the same ticket as skipped also makes an in-flight exact replay safe.
    db.execute("UPDATE d.pipeline_media_gate SET phase='done',retry_at='',error=? WHERE source_key=? AND ticket=?", (code, key, gate['ticket']))
    db.execute("DELETE FROM d.pipeline_media_use WHERE source_key=? AND kind<>'produced'", (key,))
    for job in jobs:
        db.execute("""UPDATE d.pipeline_job SET status='completed',source_status='skipped',hold_reason='metadata_only',
                      error_code=?,error_message=?,canonical_receipt=?,finished_at=?,updated_at=? WHERE id=?""",
                   (code, MESSAGE, encode(proof), stamp, stamp, job['id']))
        if not previous:
            db.execute("INSERT INTO d.pipeline_event(job_id,event_type,details_json,created_at) VALUES(?,'prepublish_account_excluded',?,?)", (job['id'], encode(proof), stamp))
    db.execute('INSERT OR IGNORE INTO post_preflight_exclusion VALUES(?,?,?,?,?)', (qid, key, code, encode(proof), stamp))
    return proof


def reconcile(db, *, apply=False, limit=100):
    if apply:
        db.execute(DDL)
    candidates = {r[0] for r in db.execute("""SELECT q.id FROM x_post_queue q JOIN d.pipeline_media_gate g
        ON g.source_key='x:queue:'||q.id WHERE g.phase='pending' AND g.error IN ('x_account_suspended','x_account_disabled')""")}
    if exists(db, 'post_preflight_exclusion'):
        candidates.update(r[0] for r in db.execute("""SELECT e.queue_id FROM post_preflight_exclusion e
          JOIN x_post_queue q ON q.id=e.queue_id JOIN d.pipeline_media_gate g ON g.source_key=e.source_key
          WHERE q.status<>'cancelled' OR g.phase<>'done'
             OR EXISTS(SELECT 1 FROM a.x_auto_task t WHERE t.execution_queue_id=q.id AND t.status<>'skipped')
             OR EXISTS(SELECT 1 FROM d.pipeline_job j WHERE j.source_key=e.source_key AND j.source_status NOT IN ('skipped','cancelled','canceled'))"""))
    result = dict(candidates=len(candidates), excluded=[], review=[])
    for qid in sorted(candidates)[:limit]:
        try:
            db.execute('BEGIN IMMEDIATE' if apply else 'BEGIN')
            proof = project(db, qid) if apply else inspect(db, qid)[-2]
            db.commit()
            result['excluded'].append(proof)
        except (Review, sqlite3.Error, ValueError, KeyError) as exc:
            db.rollback()
            result['review'].append(dict(queue_id=qid, reason=str(exc)[:160]))
        except BaseException:
            db.rollback()
            raise
    return result
