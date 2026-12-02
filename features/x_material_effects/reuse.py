"""One broker serializes effect-template reuse across the two independent X lanes.

Publishing databases are read-only here. Durable grants survive timeouts; a
grant is never released because a network request timed out.
"""
from contextlib import closing
from datetime import datetime,timezone
import json
import os
from pathlib import Path
import sqlite3
from urllib.error import HTTPError
from .collector import readonly,request,LEDGERS
from .selection import config_enabled,POLICY
from .store import ROOT
from .window import days, history_conflict, task_completed_at

AUTO_PATHS={'ordinary':'/mnt/data-disk/x-auto-post-publisher/x-auto-post.sqlite3',
            'tag':'/mnt/data-disk/x-tag-publisher/auto/x-auto-post.sqlite3'}

def same_pool(source, prior_lane, prior_id, prior_account):
    """Only different accounts in the same verified submission may share."""
    if not source or not source.get('_pool_run') or str(prior_account) == str(source['account_id']):
        return False
    if prior_lane != source['_lane'] or not prior_id:
        return False
    try:
        loader = publisher_task if source.get('_publisher_context') else task
        prior = loader(prior_lane, prior_id)
    except ValueError:
        return False
    return prior.get('_pool_run') == source['_pool_run']


def sibling_context(source, context, account_id):
    if not source or not source.get('_pool_run'):
        return False
    data = json.loads(context or '{}')
    return same_pool(source, data.get('lane'), data.get('task_id'), account_id)


def pool_scope(context):
    if not context:
        return ''
    source = publisher_task(context['lane'], context['task_id'])
    return source['_lane'] + ':' + str(source['_pool_run']) if source.get('_pool_run') else ''


def freeze_context(context):
    """Only the broker's frozen template can authorize a database window."""
    if not context:
        return {}, ''
    source = publisher_task(context['lane'], context['task_id'])
    frozen = dict(lane=context['lane'], task_id=context['task_id'])
    if '_material_window_days' in source:
        frozen['material_window_days'] = days(source['_material_window_days'])
    scope = source['_lane'] + ':' + str(source['_pool_run']) if source.get('_pool_run') else ''
    return frozen, scope


def reservation_conflict(db, material_id, account_id, scope):
    for row in db.execute('''SELECT r.share_scope,m.account_ids_json FROM x_post_manual_material_reservation r
        JOIN x_post_manual_run m ON m.id=r.manual_run_id WHERE r.material_key=? AND r.state='active' ''',(material_id,)):
        if not scope or row['share_scope'] != scope or str(account_id) in {str(a) for a in json.loads(row['account_ids_json'])}:
            return True
    return False


def local_conflict(db, material_id, account_id, *, reuse_context=None):
    source = publisher_task(reuse_context['lane'], reuse_context['task_id']) if reuse_context else None
    if source and str(source['account_id']) != str(account_id):
        return True
    if db.execute('''SELECT 1 FROM x_post_material_pool p WHERE p.material_key=?
        AND NOT EXISTS(SELECT 1 FROM x_post_queue q WHERE q.pool_item_id=p.id) LIMIT 1''',(material_id,)).fetchone():
        return True
    for row in db.execute('''SELECT q.account_id,q.status,l.unknown_outcome,l.status AS log_status,
        CASE WHEN q.status='published' OR coalesce(l.x_post_id,'')<>'' OR coalesce(relay.repost_id,'')<>''
            THEN coalesce(nullif(relay.reposted_at,''),l.published_at) ELSE q.updated_at END AS completed_at,
        relay.unknown_outcome AS relay_unknown,relay.status AS relay_status,m.reuse_context_json
        FROM x_post_queue q LEFT JOIN x_post_publish_log l ON l.queue_id=q.id
        LEFT JOIN x_post_repost_ledger relay ON relay.queue_id=q.id
        LEFT JOIN x_post_manual_run m ON m.id=q.manual_run_id WHERE q.material_key=?''',(material_id,)):
        if sibling_context(source, row['reuse_context_json'], row['account_id']):
            continue
        if (row['status'] not in ('published','failed','cancelled')
            or row['unknown_outcome'] or row['log_status'] in ('post_creating','repost_creating')
            or row['relay_unknown'] or row['relay_status'] == 'needs_review'
            or history_conflict(source or dict(account_id=account_id), row['account_id'], row['completed_at'])):
            return True
    return False


def lane():return 'tag' if '/x-tag-publisher/' in os.environ.get('X_AUTO_POST_DB_PATH','') else 'ordinary'

def client(action,**payload):
    if action=='check' and len(payload.get('material_ids',[]))>500:
        ids=payload['material_ids'];blocked=set();reasons={}
        for offset in range(0,len(ids),500):
            part = client(action,**dict(payload,material_ids=ids[offset:offset+500]))
            blocked.update(part['blocked'])
            reasons.update(part.get('reasons', {}))
        result = dict(ok=True,blocked=sorted(blocked))
        if payload.get('explain'):result['reasons'] = reasons
        return result
    token=os.environ.get('X_POST_AUTO_INTERNAL_TOKEN') or os.environ.get('X_AUTO_POST_INTERNAL_TOKEN') or os.environ.get('X_TAG_ACCOUNT_BROKER_TOKEN')
    if not token:raise RuntimeError('x_effect_broker_credentials_missing')
    result=request('http://127.0.0.1:8899/internal/x-material-effects/reuse',token,dict(action=action,**payload))
    if not result.get('ok'):raise RuntimeError('x_effect_material_reserved')
    return result

def publisher_request(action, **payload):
    """Keep broker failures distinct from OAuth failures at the publisher boundary."""
    from features.x_posts.service import XPostError
    try:
        return client(action, **payload)
    except HTTPError as exc:
        status = exc.code
        exc.close()
        if status == 400:
            raise XPostError('x_effect_context_invalid', '发布选材记录与原任务不一致，请核对任务记录', 409) from None
        if status in (401, 403):
            raise XPostError('x_effect_broker_auth_failed', '发布选材服务内部鉴权失败，请检查服务配置', 503) from None
        raise XPostError('x_effect_context_unavailable', '发布选材记录暂时无法读取，保留原素材等待重试', 503) from None
    except RuntimeError as exc:
        if str(exc) == 'x_effect_material_reserved':
            raise XPostError('x_effect_material_reserved', '该素材存在其他任务占用或本账号发布记录，已阻止重复发布', 409) from None
        raise XPostError('x_effect_context_unavailable', '发布选材服务配置不可用，保留原素材等待重试', 503) from None
    except (OSError, ValueError):
        raise XPostError('x_effect_context_unavailable', '发布选材记录暂时无法读取，保留原素材等待重试', 503) from None


def publisher_task(lane_name, task_id):
    """Read the broker's verified identity summary without opening its owner's DB."""
    from features.x_posts.service import XPostError
    result = publisher_request('context', lane=lane_name, task_id=task_id)
    source = result.get('item')
    if (not isinstance(source, dict) or source.get('id') != int(task_id)
            or source.get('_lane') != lane_name or not source.get('account_id')
            or type(source.get('_effect_policy')) is not bool
            or type(source.get('_pool_run')) is not int):
        raise XPostError('x_effect_context_invalid', '发布选材服务返回的任务身份不一致，已停止本次发布', 503)
    if '_material_window_days' in source:
        try:
            days(source['_material_window_days'])
        except ValueError:
            raise XPostError('x_effect_context_invalid', '发布素材窗口期无效，保留原任务等待核对', 503) from None
    return dict(source, _publisher_context=True)


def task(lane_name,task_id):
    if lane_name not in AUTO_PATHS:raise ValueError('invalid_lane')
    with closing(readonly(AUTO_PATHS[lane_name])) as db:
        row=db.execute('SELECT * FROM x_auto_task WHERE id=?',(int(task_id),)).fetchone()
        if not row:raise ValueError('task_missing')
        data=dict(row)
        version=db.execute('SELECT config_json FROM x_auto_template_version WHERE template_id=? AND version=?',(row['template_id'],row['template_version'])).fetchone()
        run = db.execute('SELECT blacklist_snapshot_json FROM x_auto_run WHERE id=?',(row['run_id'],)).fetchone()
        from features.publish_candidate_pool import POLICY as POOL_POLICY
        pool = json.loads(run[0]).get('candidate_pool', {}) if run else {}
        config = json.loads(version[0]) if version else {}
        effect = bool(config_enabled(config))
        window = days(config['material_window_days']) if 'material_window_days' in config else None
        is_pool = pool.get('policy') == POOL_POLICY and str(row['account_id']) in pool.get('account_ids', [])
        if not effect and not is_pool and window is None:raise ValueError('reuse_policy_not_frozen')
        data.update(_pool_run=int(row['run_id']) if is_pool else 0, _effect_policy=effect, _lane=lane_name)
        if window is not None:data['_material_window_days'] = window
        return data

def conflicts(material_ids,account_id,*,own_lane='',own_task=0,own_external='',source=None,explain=False):
    blocked = {} if explain else set()
    priorities = {'active': 1, 'receipt': 2, 'history': 3, 'manual_pool': 4}
    def block(material_id, reason):
        key = str(material_id)
        if not explain:
            blocked.add(key)
        elif key not in blocked or priorities[reason] > priorities[blocked[key]]:
            blocked[key] = reason

    ids=list(dict.fromkeys(str(v) for v in material_ids));marks=','.join('?' for _ in ids)
    if not ids:return blocked
    for lane_name,path in zip(('ordinary','tag'),LEDGERS):
        with closing(readonly(path)) as db:
            for r in db.execute(f'''SELECT q.material_key,q.account_id,q.status,l.unknown_outcome,mr.external_task_key,
                    CASE WHEN q.status='published' OR coalesce(l.x_post_id,'')<>'' OR coalesce(relay.repost_id,'')<>''
                        THEN coalesce(nullif(relay.reposted_at,''),l.published_at) ELSE q.updated_at END AS completed_at,
                    l.status AS log_status,relay.unknown_outcome AS relay_unknown,relay.status AS relay_status,mr.reuse_context_json
                    FROM x_post_queue q LEFT JOIN x_post_publish_log l ON l.queue_id=q.id
                    LEFT JOIN x_post_repost_ledger relay ON relay.queue_id=q.id
                    LEFT JOIN x_post_manual_run mr ON mr.id=q.manual_run_id
                    WHERE q.material_key IN ({marks})''',ids):
                if lane_name==own_lane and own_external and r['external_task_key']==own_external:continue
                if sibling_context(source, r['reuse_context_json'], r['account_id']):continue
                if r['unknown_outcome'] or r['relay_unknown'] or r['relay_status']=='needs_review' or r['status']=='unknown':
                    block(r['material_key'], 'receipt')
                elif r['status'] not in ('published','failed','cancelled') or r['log_status'] in ('post_creating','repost_creating'):
                    block(r['material_key'], 'active')
                elif history_conflict(source or dict(account_id=account_id), r['account_id'], r['completed_at']):
                    block(r['material_key'], 'history')
            for r in db.execute(f'''SELECT p.material_key FROM x_post_material_pool p WHERE p.material_key IN ({marks})
                    AND NOT EXISTS(SELECT 1 FROM x_post_queue q WHERE q.pool_item_id=p.id)''',ids):
                block(r[0], 'manual_pool')
            for r in db.execute(f'''SELECT r.material_key,m.external_task_key,m.reuse_context_json,m.account_ids_json FROM x_post_manual_material_reservation r
                    JOIN x_post_manual_run m ON m.id=r.manual_run_id WHERE r.state='active' AND r.material_key IN ({marks})''',ids):
                accounts = json.loads(r['account_ids_json'])
                if len(accounts) == 1 and sibling_context(source, r['reuse_context_json'], accounts[0]):continue
                if lane_name!=own_lane or not own_external or r['external_task_key']!=own_external:
                    block(r[0], 'active')
    for name,path in AUTO_PATHS.items():
        with closing(readonly(path)) as db:
            for r in db.execute(f'SELECT id,account_id,material_id,status,unknown_outcome,published_at_utc,finished_at_utc,updated_at FROM x_auto_task WHERE material_id IN ({marks})',ids):
                if name==own_lane and int(r['id'])==int(own_task):continue
                if same_pool(source,name,r['id'],r['account_id']):continue
                if r['unknown_outcome'] or r['status']=='unknown':
                    block(r['material_id'], 'receipt')
                elif r['status'] not in ('published','failed','canceled','no_candidate','skipped'):
                    block(r['material_id'], 'active')
                elif history_conflict(source or dict(account_id=account_id), r['account_id'], task_completed_at(dict(r))):
                    block(r['material_id'], 'history')
    return blocked

def handle(payload,root=ROOT):
    action=payload.get('action');name=payload.get('lane','ordinary');tid=int(payload.get('task_id',0));account=str(payload.get('account_id',''))
    if action == 'context':
        source = task(name, tid)
        fields = ('id', 'run_id', 'account_id', 'material_id', '_pool_run', '_effect_policy', '_lane')
        if '_material_window_days' in source:fields += ('_material_window_days',)
        return dict(ok=True, item={key: source[key] for key in fields})
    if action=='check':
        ids=payload.get('material_ids',[])
        if not isinstance(ids,list) or len(ids)>1000 or any(not str(v).isdigit() for v in ids):raise ValueError('invalid_material_ids')
        # Preview uses synthetic positive task IDs. At selection time no real
        # material is frozen yet, so the read-only check excludes no task.
        source = task(name, tid) if payload.get('candidate_pool') is True else None
        if source and not source.get('_pool_run'):raise ValueError('pool_policy_not_frozen')
        if source and str(source['account_id']) != account:raise ValueError('identity_mismatch')
        if source is None and payload.get('material_window_days') is not None:
            # Advisory preview/selection only. Reservation and execution always
            # reload the real task's immutable template version below.
            source = dict(account_id=account, _pool_run=0, _effect_policy=False, _lane=name,
                          _material_window_days=days(payload['material_window_days']))
        explain = payload.get('explain') is True
        blocked = conflicts(ids,account,own_lane=name,source=source,explain=explain)
        result = dict(ok=True,blocked=sorted(blocked))
        if explain:result['reasons'] = blocked
        return result
    if action not in ('reserve','execution'):raise ValueError('invalid_action')
    source=task(name,tid);mid=str(payload.get('material_id',''))
    if not mid.isdigit() or str(source['account_id'])!=account:raise ValueError('identity_mismatch')
    if source.get('material_id') and str(source['material_id'])!=mid:raise ValueError('material_mismatch')
    if action=='execution' and str(source.get('material_id'))!=mid:raise ValueError('material_not_frozen')
    external=str(payload.get('external_task_key',''))
    if external:
        from types import SimpleNamespace
        from features.x_auto_posts.operator_retry import execution_key
        if external!=execution_key(SimpleNamespace(db_path=AUTO_PATHS[name]),SimpleNamespace(**source)):
            raise ValueError('external_identity_mismatch')
    now=datetime.now(timezone.utc).isoformat()
    with closing(sqlite3.connect(str(Path(root)/'reuse.sqlite3'),timeout=15)) as db:
        db.row_factory=sqlite3.Row
        db.execute('CREATE TABLE IF NOT EXISTS grants(lane TEXT,task_id INTEGER,account_id TEXT,material_id TEXT,state TEXT,external_key TEXT,created_at TEXT,PRIMARY KEY(lane,task_id))')
        db.execute('CREATE INDEX IF NOT EXISTS grants_material ON grants(material_id,state,account_id)')
        db.execute('BEGIN IMMEDIATE')
        existing=db.execute('SELECT * FROM grants WHERE lane=? AND task_id=?',(name,tid)).fetchone()
        if existing and existing['account_id']!=account:raise ValueError('grant_identity_conflict')
        if existing and existing['material_id']!=mid:
            if action!='reserve' or source.get('material_id') or existing['external_key']:
                raise ValueError('grant_identity_conflict')
            # The caller holds this task's selection transaction. No material
            # has been frozen or sent to the publishing owner yet.
            db.execute('DELETE FROM grants WHERE lane=? AND task_id=?',(name,tid))
            existing=None
        for row in db.execute("SELECT * FROM grants WHERE material_id=? AND state='active'",(mid,)).fetchall():
            if row['lane']==name and row['task_id']==tid:continue
            prior=task(row['lane'],row['task_id'])
            if prior['status'] in ('published','failed','canceled','no_candidate','skipped') and not prior.get('unknown_outcome'):
                state='finished' if prior.get('material_id') else 'released'
                db.execute('UPDATE grants SET state=? WHERE lane=? AND task_id=?',(state,row['lane'],row['task_id']))
        occupied = False
        for grant in db.execute("SELECT * FROM grants WHERE material_id=? AND state<>'released' AND NOT(lane=? AND task_id=?)", (mid,name,tid)):
            if same_pool(source,grant['lane'],grant['task_id'],grant['account_id']):continue
            if (grant['state'] != 'active' and grant['account_id'] != account
                    and (source.get('_material_window_days') is not None or not source.get('_pool_run') or source.get('_effect_policy'))):
                continue
            if grant['state']=='active' or history_conflict(source, grant['account_id'],
                    task_completed_at(task(grant['lane'], grant['task_id']))):
                occupied = True
                break
        if occupied or conflicts([mid],account,own_lane=name,own_task=tid,own_external=external or (existing['external_key'] if existing else ''),source=source):
            db.rollback();return dict(ok=False,code='x_effect_material_reserved')
        if action=='execution' and not existing:raise ValueError('grant_missing')
        if existing:
            if external and existing['external_key'] not in ('',external):raise ValueError('external_identity_conflict')
            if external:db.execute('UPDATE grants SET external_key=? WHERE lane=? AND task_id=?',(external,name,tid))
        else:db.execute('INSERT INTO grants VALUES(?,?,?,?,?,?,?)',(name,tid,account,mid,'active',external,now))
        db.commit()
    return dict(ok=True,policy=POLICY,lane=name,task_id=tid,account_id=account,material_id=mid)
