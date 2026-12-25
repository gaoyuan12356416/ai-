"""Positive X GET evidence. Absence, age and API errors never prove failure."""
from datetime import datetime, timedelta, timezone
import hashlib
import html
import json
import re
import sqlite3
from pathlib import Path

from features.post_outcome_reconcile import Review, encode, one, rows, require, sync_x_run
from features.x_execution_review import refresh_auto_run


def instant(value):
    result = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
    require(result.tzinfo is not None, 'timestamp lacks timezone')
    return result


def snapshot(db, queue_id):
    q = one(db, 'SELECT * FROM x_post_queue WHERE id=?', (queue_id,))
    log = one(db, 'SELECT * FROM x_post_publish_log WHERE queue_id=?', (queue_id,))
    require(q['delivery_mode'] == 'direct' and q['source_type'] == 'material', 'delivery requires separate readback')
    require(q['account_id'] == log['account_id'] and log['x_media_id'] and log['short_url'], 'missing frozen post identity')
    ops = rows(db, "SELECT operation_id,generation,operation,request_sha256,created_at FROM pipeline_x_operation WHERE source_key=? ORDER BY operation_id", ('x:queue:' + str(queue_id),))
    post_ops = [r for r in ops if r['operation'] == 'x:POST:/2/tweets']
    require(post_ops, 'no create-post operation')
    frozen = {k: log[k] for k in ('id', 'queue_id', 'account_id', 'x_media_id', 'short_url', 'post_text', 'started_at')}
    binding = {k: q[k] for k in ('id', 'account_id', 'material_id', 'material_key', 'pool_item_id', 'manual_run_id',
                                'run_id', 'catchup_run_id', 'schedule_run_id', 'source_type', 'delivery_mode')}
    fingerprint = hashlib.sha256(encode(dict(queue=binding, log=frozen, operations=ops)).encode()).hexdigest()
    return q, log, ops, fingerprint


def frozen_mobo_link(post, log, operations):
    """The Mobo template publishes its /m/ link, not the generic ledger URL.

    Prove both the actual serialized create request and the complete returned
    text. Expand only X's own t.co entities and remove only this Post's video
    permalink. A similar caption, changed short code or shared domain fails.
    """
    from features.x_tag_verified_failure import request_digest
    original = log.get('post_text') or ''
    links = re.findall(r'https://ai\.yingliangads\.com/m/[A-Za-z0-9_-]+', original)
    if len(links) != 1 or log['short_url'] in original:
        return ''
    creates = [r for r in operations if r['operation'] == 'x:POST:/2/tweets']
    if len(creates) != 1 or creates[0].get('request_sha256') != request_digest(log):
        return ''
    text = post.get('text') or ''
    seen = False
    for entity in post.get('entities', {}).get('urls', []):
        token = entity.get('url') or ''
        expanded = entity.get('expanded_url') or ''
        if not re.fullmatch(r'https://t\.co/[a-zA-Z0-9]+', token) or text.count(token) != 1:
            return ''
        if expanded == links[0]:
            text = text.replace(token, expanded)
            seen = True
        elif (re.fullmatch(r'https://(?:x|twitter)\.com/[A-Za-z0-9_]+/status/' +
                           re.escape(str(post['id'])) + r'/video/1', expanded)
              and text.endswith(' ' + token)):
            text = text[:-len(token)-1]
        else:
            return ''
    return links[0] if seen and original in (text, html.unescape(text)) else ''


def matching_posts(posts, log, author_id, operations):
    times = [instant(op['created_at']) for op in operations if op['operation'] == 'x:POST:/2/tweets']
    found = {}
    for post in posts:
        if str(post.get('author_id', '')) != str(author_id) or not str(post.get('id', '')).isdigit():
            continue
        urls = {u.get(k, '') for u in post.get('entities', {}).get('urls', []) for k in ('expanded_url', 'unwound_url')}
        media = post.get('attachments', {}).get('media_keys', [])
        if not any(str(k).split('_', 1)[-1] == log['x_media_id'] for k in media):
            continue
        if log['short_url'] not in urls and not frozen_mobo_link(post, log, operations):
            continue
        try:
            created = instant(post['created_at'])
        except (KeyError, ValueError):
            continue
        if any(abs((created - t).total_seconds()) <= 300 for t in times):
            found[str(post['id'])] = post
    return list(found.values())


def timeline_readback(log, operations, account, get_json):
    times = [instant(op['created_at']) for op in operations if op['operation'] == 'x:POST:/2/tweets']
    require(times, 'no create-post operation')
    params = {'max_results': 100, 'start_time': (min(times) - timedelta(minutes=5)).strftime('%Y-%m-%dT%H:%M:%SZ'),
              'end_time': min(max(times) + timedelta(minutes=5), datetime.now(timezone.utc) - timedelta(seconds=30)).strftime('%Y-%m-%dT%H:%M:%SZ'),
              'tweet.fields': 'created_at,author_id,entities,attachments,text', 'expansions': 'attachments.media_keys'}
    posts, pages, complete = [], 0, False
    for _ in range(5):
        payload = get_json('/2/users/' + str(account['x_user_id']) + '/tweets', params)
        pages += 1
        require(isinstance(payload, dict) and isinstance(payload.get('data', []), list), 'invalid timeline response')
        posts.extend(payload.get('data', []))
        next_token = payload.get('meta', {}).get('next_token')
        if not next_token:
            complete = not bool(payload.get('errors'))
            break
        params['pagination_token'] = next_token
    found = matching_posts(posts, log, account['x_user_id'], operations)
    # Incomplete pagination could conceal a second matching post.
    return dict(result='confirmed' if complete and len(found) == 1 else 'review',
                reason='matched_author_media_url_time' if complete and len(found) == 1 else
                       'multiple_matching_posts' if len(found) > 1 else 'timeline_incomplete' if not complete else 'not_found_is_not_failure',
                post=found[0] if complete and len(found) == 1 else None,
                x_user_id=str(account['x_user_id']), pages=pages, scanned=len(posts), complete=complete)


def inspect(db, evidence):
    require(evidence.get('result') == 'confirmed', 'GET evidence is not a positive confirmation')
    q, log, operations, fingerprint = snapshot(db, int(evidence['queue_id']))
    require(fingerprint == evidence['fingerprint'], 'frozen post identity changed since readback')
    auth_table = 'x_authorized_account' if db.execute("SELECT 1 FROM sqlite_master WHERE name='x_authorized_account'").fetchone() else 'auth.x_authorized_account'
    account = one(db, 'SELECT x_user_id FROM ' + auth_table + ' WHERE id=?', (q['account_id'],))
    require(str(account['x_user_id']) == str(evidence['x_user_id']), 'readback account identity changed')
    require(len(matching_posts([evidence['post']], log, account['x_user_id'], operations)) == 1, 'platform post does not match frozen identity')
    post_id = str(evidence['post']['id'])
    log['verified_mobo_link'] = frozen_mobo_link(evidence['post'], log, operations)
    if log['verified_mobo_link']:
        require(evidence.get('complete') is True, 'incomplete Mobo readback')
        require(not db.execute("SELECT 1 FROM x_post_publish_log WHERE x_post_id=? AND queue_id<>? LIMIT 1",
                               (post_id, q['id'])).fetchone()
                and not db.execute("SELECT 1 FROM d.pipeline_publication WHERE channel='x' AND publish_id=? AND source_key<>? LIMIT 1",
                                   (post_id, 'x:queue:' + str(q['id']))).fetchone(), 'post already bound to another queue')
    require(log['status'] in {'post_creating', 'failed', 'published'} and log['x_post_id'] in ('', post_id), 'native post conflicts')
    require(not db.execute('SELECT 1 FROM x_post_repost_ledger WHERE queue_id=?', (q['id'],)).fetchone(), 'relay is not a direct post')
    key = 'x:queue:' + str(q['id'])
    job = one(db, "SELECT * FROM d.pipeline_job WHERE source_key=? AND stage='publish'", (key,))
    require(job['status'] in {'unknown', 'failed', 'completed', 'published'} and job['channel'] == 'x' and str(job['source_id']) == str(q['id']), 'execution active or changed identity')
    native_claims = rows(db, "SELECT queue_id,log_id,generation FROM pipeline_x_claim WHERE source_key=? AND stage='publish'", (key,))
    require(native_claims and all(r['queue_id'] == q['id'] and r['log_id'] == log['id'] for r in native_claims)
            and any(r['generation'] == job['generation'] for r in native_claims), 'original claim binding differs')
    central = {r['operation_id']: r for r in rows(db, 'SELECT operation_id,generation,operation,request_sha256 FROM d.pipeline_operation WHERE job_id=?', (job['id'],))}
    require(all(central.get(op['operation_id']) == {k: v for k, v in op.items() if k != 'created_at'} for op in operations), 'central operation identity differs')
    existing = rows(db, 'SELECT publish_id FROM d.pipeline_publication WHERE source_key=?', (key,))
    require(all(str(r['publish_id']) == post_id for r in existing), 'canonical publication conflicts')
    tasks = rows(db, 'SELECT * FROM a.x_auto_task WHERE execution_queue_id=?', (q['id'],))
    require(len(tasks) <= 1, 'multiple auto owners')
    for task in tasks:
        require(str(task['account_id']) == str(q['account_id']) and str(task['material_id']) == str(q['material_id'])
                and task['execution_run_id'] == q['manual_run_id'] and task['execution_log_id'] in (None, log['id'])
                and task['publish_id'] in ('', post_id) and task['status'] in {'unknown', 'retry_wait', 'reconciling', 'failed', 'ready', 'published'}
                and not any(task[k] for k in ('claim_token', 'claim_worker', 'lease_expires_at_utc')), 'auto ownership or claim changed')
    if q['pool_item_id'] is not None:
        pool = one(db, 'SELECT * FROM x_post_material_pool WHERE id=?', (q['pool_item_id'],))
        require(pool['material_key'] == q['material_key'] and pool['status'] in {'unpublished', 'published'}, 'material pool identity changed')
    return q, log, tasks, job


def project(db, evidence):
    q, log, tasks, job = inspect(db, evidence)
    post_id = str(evidence['post']['id'])
    published_at = instant(evidence['post']['created_at']).strftime('%Y-%m-%dT%H:%M:%SZ')
    stamp = datetime.now(timezone.utc).isoformat(timespec='seconds')
    post_url = 'https://x.com/i/web/status/' + post_id
    proof = dict(kind='x_platform_get_readback', queue_id=q['id'], log_id=log['id'],
                 fingerprint=evidence['fingerprint'], checked_at=evidence['checked_at'],
                 x_user_id=evidence['x_user_id'], publish_id=post_id, published_at=published_at,
                 media_id=log['x_media_id'], short_url=log['short_url'])
    if log.get('verified_mobo_link'):
        proof.update(matched_url=log['verified_mobo_link'], match='frozen_mobo_body_and_media')
    db.execute("UPDATE x_post_publish_log SET status='published',unknown_outcome=0,x_post_id=?,x_post_url=?,published_at=?,error_code='',error_message='',updated_at=? WHERE id=?", (post_id, post_url, published_at, stamp, log['id']))
    db.execute("UPDATE x_post_queue SET status='published',updated_at=? WHERE id=?", (stamp, q['id']))
    if q['pool_item_id'] is not None:
        db.execute("UPDATE x_post_material_pool SET status='published',published_at=?,last_checked_at=?,last_error_code='',last_error_message='',updated_at=? WHERE id=? AND status='unpublished'", (published_at, stamp, stamp, q['pool_item_id']))
    sync_x_run(db, q, stamp)
    for task in tasks:
        db.execute("UPDATE a.x_auto_task SET status='published',unknown_outcome=0,publish_id=?,publish_url=?,published_at_utc=?,execution_log_id=?,error_code='',error_message='',claim_phase='',next_attempt_at_utc='',finished_at_utc=?,updated_at=? WHERE id=?", (post_id, post_url, published_at, log['id'], published_at, stamp, task['id']))
        db.execute("UPDATE a.x_auto_material_ledger SET last_task_status='published',updated_at=? WHERE task_id=?", (stamp, task['id']))
        refresh_auto_run(db, task['run_id'], stamp)
    db.execute("INSERT INTO d.pipeline_publication(source_key,job_id,channel,owner_user_id,owner_tenant_key,required_module,node_id,publish_id,published_at,proof_json) VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(source_key) DO NOTHING",
               (job['source_key'], job['id'], 'x', job['owner_user_id'], job['owner_tenant_key'], job['required_module'], job['node_id'], post_id, published_at, encode(proof)))
    db.execute("UPDATE d.pipeline_job SET status='completed',source_status='published',error_code='',error_message='',canonical_receipt=?,finished_at=?,updated_at=? WHERE id=? AND generation=?", (encode(proof), published_at, stamp, job['id'], job['generation']))
    db.execute('DELETE FROM d.pipeline_resource WHERE job_id=? AND generation=? AND quarantined=1 AND legacy=0', (job['id'], job['generation']))
    db.execute("INSERT INTO d.pipeline_event(job_id,event_type,details_json,created_at) VALUES(?,'x_platform_readback_confirmed',?,?)", (job['id'], encode(proof), stamp))
    db.execute('INSERT OR REPLACE INTO x_readback_settled(queue_id,publish_id,proof_json,settled_at) VALUES(?,?,?,?)', (q['id'], post_id, encode(proof), stamp))
    return proof


def reconcile(db, lane, evidence_dir, *, apply=False, limit=100):
    result = dict(confirmed=[], review=[])
    if not evidence_dir or not Path(evidence_dir).exists():
        return result
    if apply:
        db.execute('CREATE TABLE IF NOT EXISTS x_readback_settled(queue_id INTEGER PRIMARY KEY,publish_id TEXT NOT NULL,proof_json TEXT NOT NULL,settled_at TEXT NOT NULL)')
    for path in sorted(Path(evidence_dir).glob(lane + '-*.json'))[:limit]:
        try:
            evidence = json.loads(path.read_text())
            require(evidence['lane'] == lane, 'lane changed')
            db.execute('BEGIN IMMEDIATE' if apply else 'BEGIN')
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='x_readback_settled'").fetchone():
                settled = db.execute('SELECT publish_id FROM x_readback_settled WHERE queue_id=?', (evidence['queue_id'],)).fetchone()
                if settled:
                    # Check attached projections too: WAL commits can be partial.
                    q, log, tasks, job = inspect(db, evidence)
                    if log['status'] == 'published' and job['status'] in {'completed', 'published'} and all(t['status'] == 'published' and not t['unknown_outcome'] for t in tasks):
                        db.commit()
                        continue
            proof = project(db, evidence) if apply else dict(queue_id=evidence['queue_id'], publish_id=evidence['post']['id'])
            if not apply:
                inspect(db, evidence)
            db.commit()
            result['confirmed'].append(proof)
        except (Review, ValueError, KeyError, sqlite3.Error, OSError) as exc:
            db.rollback()
            result['review'].append(dict(file=path.name, reason=str(exc)[:160]))
    return result
