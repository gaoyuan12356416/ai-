"""Settle one stopped X Tag direct Post from its original worker evidence.

No network, resubmission or time-based inference. A central intent precedes
native credential issuance. The worker cannot send a Post without that permit.
"""
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re

from features.post_outcome_reconcile import MEDIA, encode, one, require, rows, stopped_proof, sync_x_run
from features.reconciled_failure_time import failure_event, instant
from features.x_execution_review import refresh_auto_run

POST = 'x:POST:/2/tweets'
REFUSALS = {'400': '请求参数无效', '402': '应用额度不足', '403': '账号无权使用该功能'}
BEFORE_ISSUE = {'x_auto_hit_origin_invalid': '自动任务来源或状态校验未通过',
                'x_accounts_unavailable': '账号服务不可用'}
MEDIA_PHASES = {'x_preflight', 'x_media_initialized', 'x_media_ready', 'x_media_uploaded'}


def request_digest(log):
    body = json.dumps({'text': log['post_text'], 'media': {'media_ids': [log['x_media_id']]}},
                      ensure_ascii=False, separators=(',', ':')).encode()
    details = dict(method='POST', path='/2/tweets', body_sha256=hashlib.sha256(body).hexdigest())
    return hashlib.sha256(encode(details).encode()).hexdigest()


def inspect(db, queue_id, evidence_dir):
    key = 'x:queue:' + str(queue_id)
    job, operations, proof = stopped_proof(db, key, 'x')
    generation = job['generation']
    require(str(job['source_id']) == str(queue_id) and job['external_intent']
            and not job['canonical_receipt'], 'dispatch identity changed or final receipt present')
    event = failure_event(db, job)
    require(event and instant(event['recorded_at']) <= datetime.now(timezone.utc), 'missing worker stop time')
    deliveries = rows(db, 'SELECT * FROM x_tag_failed_delivery WHERE job_id=? AND generation=?',
                      (job['id'], generation))
    accepted = {r['delivery_id'] for r in proof['terminal_deliveries']}
    require(deliveries and all(r['source_key'] == key and r['node_id'] == job['node_id']
            and r['error_code'] == job['error_code'] and r['receipt_id'] in accepted for r in deliveries),
            'worker failure does not match acknowledged delivery')
    require(not (Path(evidence_dir) / ('x-tag-%s.json' % queue_id)).exists()
            and not db.execute('SELECT 1 FROM x_readback_settled WHERE queue_id=?', (queue_id,)).fetchone(),
            'positive Post readback takes priority')
    q = one(db, 'SELECT * FROM x_post_queue WHERE id=?', (queue_id,))
    log = one(db, 'SELECT * FROM x_post_publish_log WHERE queue_id=?', (queue_id,))
    task = one(db, 'SELECT * FROM a.x_auto_task WHERE execution_queue_id=?', (queue_id,))
    parent = one(db, 'SELECT * FROM x_post_manual_run WHERE id=?', (q['manual_run_id'],))
    ledger = one(db, 'SELECT * FROM a.x_auto_material_ledger WHERE task_id=?', (task['id'],))
    require(q['source_type'] == 'material' and q['delivery_mode'] == 'direct'
            and q['status'] == 'publishing' and log['status'] == 'post_creating'
            and log['unknown_outcome'] and log['attempt_count'] == 1 and log['x_media_id']
            and not any(log[k] for k in ('x_post_id', 'x_post_url', 'published_at'))
            and not db.execute('SELECT 1 FROM x_post_repost_ledger WHERE queue_id=?', (queue_id,)).fetchone(),
            'not a single direct Post awaiting its outcome')
    require(task['status'] in {'ready', 'retry_wait', 'failed', 'unknown', 'reconciling'}
            and not any(task[k] for k in ('publish_id', 'publish_url', 'published_at_utc',
                                         'claim_worker', 'claim_token', 'lease_expires_at_utc')),
            'auto owner active or positive receipt present')
    require(str(task['account_id']) == str(log['account_id']) == str(q['account_id'])
            and str(task['material_id']) == str(ledger['material_id']) == str(q['material_id'])
            and ledger['canonical_queue_id'] == queue_id and ledger['confirmed_at_utc']
            and ledger['run_id'] == task['run_id'] and ledger['template_id'] == task['template_id']
            and task['execution_log_id'] in (None, log['id']) and task['execution_run_id'] == parent['id']
            and parent['trigger_source'] == 'auto_template' and parent['expected_count'] == 1
            and parent['external_task_key'] == 'x-auto-task-' + str(task['id']),
            'auto task, reservation or parent binding changed')
    claim = one(db, "SELECT * FROM pipeline_x_claim WHERE source_key=? AND stage='publish' AND generation=?",
                (key, generation))
    require(claim['queue_id'] == queue_id and claim['log_id'] == log['id'], 'native claim binding differs')
    native = rows(db, 'SELECT operation_id,generation,operation,request_sha256 FROM pipeline_x_operation WHERE source_key=?', (key,))
    central = {r['operation_id']: r for r in operations}
    native_ids = {r['operation_id'] for r in native}
    other = [r for r in operations if not MEDIA.fullmatch(r['operation'])]
    require(len(other) == 1 and other[0]['operation'] == POST and other[0]['request_sha256'] == request_digest(log)
            and all(r['generation'] == generation for r in operations)
            and native and len(native_ids) == len(native) and all(central.get(r['operation_id']) == r for r in native)
            and any(r['operation'].endswith('/initialize') for r in native), 'unmatched or ambiguous request history')
    phases = [{r[0] for r in db.execute(sql, (v,))} for sql, v in (
        ('SELECT phase FROM pipeline_x_checkpoint WHERE source_key=?', key),
        ('SELECT phase FROM d.pipeline_checkpoint WHERE job_id=?', job['id']))]
    require(all('x_media_uploaded' in p and p <= MEDIA_PHASES for p in phases), 'checkpoint conflict')
    missing = set(central) - native_ids
    code = job['error_code']
    match = re.fullmatch(r'X Post创建失败\(HTTP (400|402|403)\): .{0,200}', job['error_message'] or '')
    if code == 'x_upstream_error' and match and not missing:
        status = match.group(1)
        proof.update(conclusion='x_post_rejected', http_status=int(status), create_post_operations=1)
        message = 'X 拒绝创建帖子（HTTP %s，%s），已按原回执结束。' % (status, REFUSALS[status])
    else:
        require(code in BEFORE_ISSUE and missing == {other[0]['operation_id']},
                'no definitive rejection or unissued Post permit')
        # Credential issuance failure is recorded before the worker then
        # acknowledges the same failure. Neither an absent Post nor age suffices.
        failures = rows(db, "SELECT details_json,created_at FROM d.pipeline_event WHERE job_id=? AND event_type='failed' AND id<=? ORDER BY id DESC LIMIT 2",
                        (job['id'], event['id']))
        intent = one(db, 'SELECT created_at FROM d.pipeline_operation WHERE operation_id=? AND job_id=?',
                     (other[0]['operation_id'], job['id']))
        require(len(failures) == 2 and all(json.loads(r['details_json']).get('code') == code
                and instant(r['created_at']) >= instant(intent['created_at']) for r in failures),
                'missing matching permit denial and worker stop')
        proof.update(conclusion='x_post_permit_denied', create_post_operations=0)
        message = '创建帖子前%s，未发放发帖授权，原执行已停止。' % BEFORE_ISSUE[code]
    proof.update(queue_id=queue_id, log_id=log['id'], task_id=task['id'], run_id=task['run_id'],
                 original_error_code=code, failure_event_id=event['id'], failure_recorded_at=event['recorded_at'],
                 operation_id=other[0]['operation_id'], request_sha256=other[0]['request_sha256'])
    return q, log, task, job, proof, message


def settle(db, queue_id, evidence_dir, *, apply=False):
    """Caller holds one transaction across all three ledgers for this queue."""
    q, log, task, job, proof, message = inspect(db, queue_id, evidence_dir)
    if not apply:
        return proof
    stamp = datetime.now(timezone.utc).isoformat(timespec='milliseconds')
    stopped = proof['failure_recorded_at']
    code = job['error_code']
    stored = encode(proof)
    db.execute("UPDATE x_post_queue SET status='failed',updated_at=? WHERE id=?", (stamp, queue_id))
    db.execute("""UPDATE x_post_publish_log SET status='failed',unknown_outcome=0,error_code=?,
                  error_message=?,updated_at=? WHERE id=?""", (code, message, stamp, log['id']))
    sync_x_run(db, q, stopped)
    db.execute("""UPDATE a.x_auto_task SET status='failed',unknown_outcome=0,error_code=?,error_message=?,
                  execution_log_id=?,claim_phase='',next_attempt_at_utc='',updated_at=?,finished_at_utc=? WHERE id=?""",
               (code, message, log['id'], stamp, stopped, task['id']))
    db.execute("UPDATE a.x_auto_material_ledger SET last_task_status='failed',updated_at=? WHERE task_id=?",
               (stamp, task['id']))
    db.execute("""INSERT INTO a.x_auto_event(run_id,task_id,event_type,from_status,to_status,message,details_json,created_at)
                  VALUES(?,?,'x_tag_failure_verified',?,'failed',?,?,?)""",
               (task['run_id'], task['id'], task['status'], message, stored, stamp))
    refresh_auto_run(db, task['run_id'], stamp, use_task_times=True)
    db.execute("""UPDATE d.pipeline_job SET status='failed',source_status='failed',finished_at=?,updated_at=?,
                  canonical_receipt=? WHERE id=? AND generation=?""", (stopped, stamp, stored, job['id'], job['generation']))
    # Only the ended task's own dispatch quarantine. Keep the permanent queue,
    # account/material reservation, claims, Post attempts and all original receipts.
    db.execute("""DELETE FROM d.pipeline_resource WHERE job_id=? AND generation=? AND resource_key=?
                  AND quarantined=1 AND legacy=0""", (job['id'], job['generation'], 'task:' + job['source_key']))
    db.execute("INSERT INTO d.pipeline_event(job_id,event_type,details_json,created_at) VALUES(?,'x_tag_failure_verified',?,?)",
               (job['id'], stored, stamp))
    return proof
