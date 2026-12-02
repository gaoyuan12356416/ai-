"""Register this incident's new planned FB tasks through the live store's offer path."""
import argparse
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys

NATIVE_RUNS = (434,435)
TEMPLATE, VERSION = 11,3


def runtime():
    pid=subprocess.check_output(['systemctl','show','pipeline-coordinator.service','-p','MainPID','--value'],text=True).strip()
    os.environ.update(dict(v.split('=',1) for v in Path('/proc',pid,'environ').read_bytes().decode().split('\0') if '=' in v))
    root=Path('/opt/pipeline-dispatch/current').resolve()
    sys.path.insert(0,str(root))
    from features.pipeline_dispatch.service import build_registry
    from features.pipeline_dispatch.owners import OwnerResolver
    from features.pipeline_dispatch.core import DispatchStore,utcnow
    config=json.loads(Path('/etc/pipeline-coordinator.json').read_text())
    # The live database is already migrated. Attach without running startup
    # migrations or rewriting another task's existing resource isolation.
    class ExistingStore(DispatchStore):
        def __init__(self):
            self.path=config['db_path']
            self.clock=utcnow
            self.capability_exclusions=config.get('node_capability_exclusions') or {}
    return config,build_registry(config).adapters['fb','auto'],OwnerResolver(config['paths']['youtube']),ExistingStore()


def expected(row):
    return (row and row['run_id'] in NATIVE_RUNS and row['template_id']==TEMPLATE
            and row['template_version']==VERSION and row['status']=='planned'
            and row['video_template']=='random_overlay' and not row['attempt_count']
            and not row['unknown_outcome'] and not row['graph_post_id'] and not row['lease_owner'])


def freeze(path):
    cfg,adapter,owners,store=runtime()
    with adapter.connect() as conn:
        rows=conn.execute('SELECT id FROM fb_auto_task WHERE run_id IN (?,?) ORDER BY id',NATIVE_RUNS).fetchall()
    items=[]
    for entry in rows:
        row=adapter.read(entry['id'])
        if not expected(row):continue
        offer=adapter.project(row)
        if offer and offer['stage']=='prepare' and offer['execution_available']:
            items.append(dict(task_id=row['id'],run_id=row['run_id'],fingerprint=offer['canonical_fingerprint']))
    info=dict(runs=NATIVE_RUNS,template_id=TEMPLATE,version=VERSION,db_path=store.path,
              items=items,created_at=store.now())
    path.parent.mkdir(parents=True,exist_ok=True)
    with path.open('x') as stream:json.dump(info,stream,ensure_ascii=False,indent=2)
    path.chmod(0o600)
    print(json.dumps(dict(status='frozen',tasks=len(items),plan=str(path),sha256=hashlib.sha256(path.read_bytes()).hexdigest())))


def apply(path):
    info=json.loads(path.read_text())
    assert info['runs']==list(NATIVE_RUNS) and info['template_id']==TEMPLATE and info['version']==VERSION
    cfg,adapter,owners,store=runtime()
    assert info['db_path']==store.path
    counts=dict(offered=0,already_present=0,native_changed=0,deferred=0)
    receipt=path.with_suffix('.receipts.jsonl')
    with receipt.open('a',buffering=1) as audit:
        receipt.chmod(0o600)
        for item in info['items']:
            key='fb:auto:'+str(item['task_id'])
            with closing(sqlite3.connect(Path(store.path).as_uri()+'?mode=ro',uri=True)) as conn:
                existing=conn.execute("SELECT id FROM pipeline_job WHERE source_key=? AND stage='prepare'",(key,)).fetchone()
            if existing:
                counts['already_present']+=1;continue
            row=adapter.read(item['task_id'])
            if not expected(row):counts['native_changed']+=1;continue
            offer=adapter.project(row)
            if (not offer or offer['stage']!='prepare' or not offer['execution_available']
                    or offer['canonical_fingerprint']!=item['fingerprint']):
                counts['native_changed']+=1;continue
            offer,=owners.resolve([offer])
            try:
                job=store.offer(offer)
                state='offered' if job else 'native_changed'
                counts[state]+=1
                audit.write(json.dumps(dict(task_id=item['task_id'],job_id=job['id'] if job else None,
                    state=state,at=store.now()))+'\n')
            except sqlite3.OperationalError:
                counts['deferred']+=1
                audit.write(json.dumps(dict(task_id=item['task_id'],state='deferred',at=store.now()))+'\n')
            if sum(counts.values())%100==0:print(json.dumps(counts),flush=True)
    print(json.dumps(dict(status='finished',**counts)),flush=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=['freeze','apply'])
    parser.add_argument('plan',type=Path)
    args=parser.parse_args();path=args.plan.resolve()
    assert path.is_relative_to('/mnt/data-disk/fb-percentile-repair-20261202')
    if args.action=='freeze':freeze(path)
    else:apply(path)
