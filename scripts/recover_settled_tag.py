"""Authorize one next generation of explicitly selected, reconciled pre-Post failures.
The terminal negative receipt must match the original failure delivery on both
ledgers. This operator path never selects accounts or calls a platform.
"""
import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.recover_x_media_interrupted import (
    AUTH, apply, collect, connect, digest, exists, now, one, require, validate
)


def check_receipt(p):
    j,q,l=p['job'],p['queue'],p['log']
    r=json.loads(j['canonical_receipt'] or '{}')
    key='x:queue:'+str(q['id'])
    require(j['status']=='failed' and j['generation']==1 and j['source_key']==key
            and str(j['source_id'])==str(q['id']) and j['error_code']==l['error_code']
            and not l['x_post_url'] and not l['unknown_outcome'] and l['queue_id']==q['id']
            and j['finished_at'] and (not j['lease_expires_at'] or j['lease_expires_at']<=now()),
            'not_settled_failure')
    require(r.get('conclusion')=='media_failed_before_post' and r.get('create_post_operations')==0
            and r.get('source_key')==key and r.get('job_id')==j['id'] and r.get('generation')==1
            and not p['receipts'] and r['native_operations']==len(p['native_operations']) and r['central_operations']==len(p['operations'])
            and not p['publications'] and not p['resources']
            and all(v['job_id']==j['id'] and v['resource_key']=='task:'+key for v in p['legacy_resources']),
            'missing_or_conflicting_proof')
    require(any(e['event_type']=='no_post_outcome_reconciled' and json.loads(e['details_json'])==r
                for e in p['events']), 'reconciliation_event_changed')
    require(any(e['id']==r['failure_event_id'] and e['event_type']=='failed' and
                json.loads(e['details_json'])['code']==j['error_code'] for e in p['events']),'failure_changed')
    require(len(p['history'])==1 and p['history'][0]['claim_hash']==j['claim_hash']
            and p['history'][0]['node_id']==j['node_id'],'generation_changed')
    terminal=r['terminal_deliveries']
    require(len(terminal)==1 and terminal[0]['status']=='unknown','multiple_or_missing_failures')
    fail=terminal[0]
    for d in p['deliveries']:
        require(d['generation']==1 and d['claim_hash']==j['claim_hash'],'delivery_identity_changed')
        if d['delivery_id']==fail['delivery_id']:
            require(d['request_sha256']==fail['request_sha256'] and
                    json.loads(d['response_json'])=={'accepted':True,'status':'unknown'},'terminal_delivery_changed')
        else:
            require(json.loads(d['response_json'])=={'accepted':True,'duplicate':False}
                    and any(c['checkpoint_id']==d['delivery_id'] and c['phase']=='x_media_initialized'
                            for c in p['checkpoints']), 'unexpected_later_delivery')
    require(any(d['delivery_id']==fail['delivery_id'] for d in p['deliveries']),'missing_terminal_delivery')


def check_owner(plan,item,n,armed=False):
    j,q,l=(item['proof'][k] for k in ('job','queue','log'))
    s=item['scope']
    require([int(x) for x in (j['id'],q['id'],l['id'],q['account_id'],q['material_id'])]==
            [s[k] for k in ('job','queue','log','account','material')]
            and str(l['account_id'])==str(q['account_id']) and int(q['id'])>=9000000000000,'scope_changed')
    m=one(n,'SELECT * FROM x_post_manual_run WHERE id=?',(q['manual_run_id'],))
    require(m['trigger_source']=='auto_template' and m['external_task_key']=='x-auto-task-'+str(s['task'])
            and m['status']==('running' if armed else 'completed_with_errors')
            and m['template_ref']=='x-auto-template-'+str(s['template']) and m['expected_count']==1
            and list(map(int,json.loads(m['account_ids_json'])))==[s['account']]
            and list(map(int,json.loads(m['material_ids_json'])))==[s['material']], 'parent_mismatch')
    require(not n.execute('SELECT 1 FROM x_post_queue WHERE account_id=? AND material_id=? AND id<>?',
                         (q['account_id'],q['material_id'],q['id'])).fetchone(),'other_queue_exists')
    f=one(n,'SELECT * FROM x_tag_failed_delivery WHERE job_id=?',(j['id'],))
    r=json.loads(j['canonical_receipt'])
    require(f['generation']==1 and f['node_id']==j['node_id'] and f['error_code']==j['error_code']
            and f['source_key']==j['source_key'] and f['receipt_id']==r['terminal_deliveries'][0]['delivery_id'],
            'native_failure_ack_changed')
    with closing(connect(plan['auto'])) as a:
        a.execute('BEGIN')
        t=one(a,'SELECT * FROM x_auto_task WHERE id=?',(s['task'],))
        res=one(a,'SELECT * FROM x_auto_material_ledger WHERE task_id=?',(s['task'],))
        run=one(a,'SELECT * FROM x_auto_run WHERE id=?',(s['run'],))
        require(t['status']=='failed' and not any(t[k] for k in
                ('claim_token','claim_worker','lease_expires_at_utc','publish_id','publish_url','unknown_outcome','published_at_utc'))
                and t['run_id']==s['run'] and t['template_id']==s['template']==run['template_id']
                and t['template_version']==m['template_version'] and run['status']=='partial_failed'
                and t['execution_run_id']==m['id'] and t['execution_queue_id']==q['id']
                and t['execution_log_id']==l['id'] and t['error_code']==l['error_code']
                and int(t['account_id'])==s['account'] and int(t['material_id'])==int(res['material_id'])==s['material']
                and t['content_id']==q['content_id']==res['content_id'] and res['canonical_queue_id']==q['id']
                and res['last_task_status']=='failed', 'auto_identity_changed')


def check_scope(plan):
    require(plan['items'] and len(set(i['scope']['queue'] for i in plan['items']))==len(plan['items']),'invalid_scope')
    for item in plan['items']:
        require(digest(validate(item['proof'],settled=True))==item['artifact_sha256'],'artifact_changed')


def prepare(cfg):
    plan={k:cfg[k] for k in ('central','auto')}
    plan.update(kind='settled_tag_upload',captured_at=now(),items=[])
    with closing(connect(cfg['central'])) as c, closing(connect(cfg['native'])) as n:
        c.execute('BEGIN');n.execute('BEGIN')
        for s in cfg['items']:
            p=collect(c,n,s['job'])
            require(not (exists(n,AUTH) and n.execute('SELECT 1 FROM '+AUTH+' WHERE source_key=?',
                (p['job']['source_key'],)).fetchone()),'prior_authorization')
            item=dict(native=cfg['native'],scope=s,proof=p,artifact_sha256=digest(validate(p,settled=True)))
            check_owner(plan,item,n)
            plan['items'].append(item)
    check_scope(plan)
    plan['plan_sha256']=digest(plan)
    return plan


if __name__=='__main__':
    arg=argparse.ArgumentParser(description=__doc__)
    arg.add_argument('action',choices=('plan','apply'))
    arg.add_argument('scope')
    arg.add_argument('plan')
    arg.add_argument('--backup')
    arg.add_argument('--actor')
    a=arg.parse_args()
    cfg=json.loads(Path(a.scope).read_text())
    if a.action=='plan':
        plan=prepare(cfg)
        with os.fdopen(os.open(a.plan,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600),'w') as f:
            json.dump(plan,f,ensure_ascii=False)
        print('Verified prior executions',len(plan['items']),plan['plan_sha256'])
    else:
        plan=json.loads(Path(a.plan).read_text())
        require(cfg['items']==[i['scope'] for i in plan['items']] and cfg['central']==plan['central']
                and cfg['auto']==plan['auto'] and all(i['native']==cfg['native'] for i in plan['items']),
                'different_authorized_scope')
        print(apply(plan,a.backup,a.actor))
