"""GitHub-first X-only schedule deployment; preserve live ledgers and other lanes."""
from __future__ import annotations
import argparse
import contextlib
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import time
import urllib.request

SOURCE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SOURCE))
from scripts.deploy_pipeline_runtime import verify_source, atomic_copy
from scripts.deploy_mobo_upcoming import runtime_image, test_dependencies

DATA = Path('/mnt/data-disk')
TAG = Path('/opt/x-tag-publisher/current')
OWNER = Path('/opt/x-post-automation/current')
AUTO_DB = DATA / 'x-tag-publisher/auto/x-auto-post.sqlite3'
POST_DB = DATA / 'x-tag-publisher/posts.sqlite3'
HEALTH = '/opt/publish-scheduler-health/current/scripts/publish_scheduler_health.py'
DROPIN = Path('/etc/systemd/system/x-tag-auto.service.d/99-channel-random-base.conf')
OPS = SOURCE / 'ops/x-meta-random-20261208'
TAG_FILES = ['features/x_auto_posts/' + name + '.py' for name in ('core','service','validation','publisher','target_schedule')]
TAG_FILES += ['features/social_random_schedule.py','features/x_posts/service.py','features/x_accounts/oauth_service.py','features/pipeline_dispatch/x_native.py']
OWNER_FILES = ['features/x_auto_posts/' + name + '.py' for name in ('service','validation','target_schedule')]
STATIC = ['static/x-tag-auto-publish-template.' + ext for ext in ('html','js')]


def run(*args, cwd=None, timeout=60):
    result = subprocess.run(list(map(str,args)),cwd=cwd,capture_output=True,timeout=timeout)
    if result.returncode:
        raise RuntimeError('command_failed:'+str(args[0])+':'+str(result.returncode)+':'+result.stderr.decode(errors='replace')[-1500:])
    return result.stdout.decode().strip()


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest() if Path(path).is_file() else None


def save(path, value):
    path=Path(path); temp=path.with_suffix('.next')
    temp.write_text(json.dumps(value,ensure_ascii=False,indent=2)+'\n');temp.chmod(0o600);temp.replace(path)


def show(unit, prop='ActiveState'):
    return run('systemctl','show',unit,'-p',prop,'--value')


def as_service(unit, *args, **kwargs):
    user = show(unit, 'User')
    prefix = ['runuser', '-u', user, '--'] if user else []
    return run(*prefix, *args, **kwargs)


def health(port):
    for attempt in range(30):
        try:
            with urllib.request.urlopen(f'http://127.0.0.1:{port}/health',timeout=3) as response:
                if response.status == 200: return
        except Exception: pass
        time.sleep(1)
    raise RuntimeError('health_failed:'+str(port))


def backup(db, output):
    output.touch(mode=0o600)
    with contextlib.closing(sqlite3.connect(db.as_uri()+'?mode=ro',uri=True,timeout=15)) as src:
        with contextlib.closing(sqlite3.connect(output)) as dest:
            src.backup(dest,pages=512,sleep=.05)
            assert dest.execute('PRAGMA quick_check').fetchone()[0]=='ok'


def private_copy(source, target, root):
    if not target.resolve().is_relative_to(root.resolve()):
        raise RuntimeError('candidate_path_escapes_runtime:'+str(target))
    target.parent.mkdir(parents=True,exist_ok=True)
    atomic_copy(source,target)


def stage(folder, effective):
    commit=verify_source(SOURCE,'HEAD')
    assert run('findmnt','-rn','-o','UUID','--mountpoint',DATA)=='3e8ac4e8-7770-456d-9e89-2ec5dd405fa8'
    assert shutil.disk_usage(DATA).free > AUTO_DB.stat().st_size+POST_DB.stat().st_size+2*1024**3
    folder.mkdir(parents=True,exist_ok=False);folder.chmod(0o755)
    info=dict(commit=commit,source=str(SOURCE),effective_date=effective,tag_before=str(TAG.resolve()),owner_before=str(OWNER.resolve()),files={},static={},status='staging')
    info['tag_image']=runtime_image(TAG.resolve())
    baseline=json.loads((OPS/'runtime-baseline.json').read_text())
    ordinary=json.loads((OPS/'owner-baseline.json').read_text())
    for lane,live,files,expected in [('tag',TAG,TAG_FILES,baseline),('owner',OWNER,OWNER_FILES,ordinary)]:
        candidate=folder/lane
        candidate.mkdir()
        run('cp','-a','--reflink=auto',str(live.resolve())+'/.',candidate,timeout=180)
        records={}
        for rel in files:
            old=sha(live/rel)
            if rel in expected:
                assert old==expected[rel], 'live_source_changed:'+lane+':'+rel
            elif old is not None:
                assert old==sha(SOURCE/rel), 'new_module_collision:'+lane+':'+rel
            records[rel]={'before':old}
            if lane=='tag' or rel.endswith('/target_schedule.py'):
                private_copy(SOURCE/rel,candidate/rel,candidate)
        if lane=='owner':
            run('git','apply','--check',OPS/'owner.patch',cwd=candidate)
            run('git','apply',OPS/'owner.patch',cwd=candidate)
        for rel in files:
            compile((candidate/rel).read_bytes(),rel,'exec')
            records[rel]['after']=sha(candidate/rel)
            if (live/rel).exists():
                old=folder/'before'/lane/rel;old.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(live/rel,old)
        info['files'][lane]=records
    static_base=json.loads((OPS/'static-baseline.json').read_text())
    for rel in STATIC:
        for root in [Path('/usr/share/nginx/html'),Path('/root/drama_material_service/static')]:
            target=root/Path(rel).name
            assert sha(target)==static_base[rel], 'public_asset_changed:'+str(target)
            copy=folder/'before'/'static'/str(len(info['static']))
            copy.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(target,copy)
            info['static'][str(target)]={'before':sha(target),'after':sha(SOURCE/rel),'source':rel,'backup':str(copy)}
        private_copy(SOURCE/rel,folder/'tag'/rel,folder/'tag')
    info['dropin_before']=DROPIN.read_text() if DROPIN.exists() else None
    assert info['dropin_before'] is None, 'existing_random_schedule_override'
    backup(AUTO_DB,folder/'auto-before.sqlite3');backup(POST_DB,folder/'posts-before.sqlite3')
    # Test copies only; source helpers never replace existing runtime modules.
    todo=['tests/test_x_meta_random.py','tests/test_x_batch_material_limit.py','scripts/test_x_auto_post_validation.py','scripts/test_x_post_auto_template_bridge.py']
    seen=set()
    while todo:
        rel=todo.pop()
        if rel in seen:continue
        seen.add(rel);src=SOURCE/rel;dest=folder/'tag'/rel;dest.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(src,dest)
        todo.extend(test_dependencies(src)-seen)
    for rel in ['features/fb_auto_posts/target_schedule.py','features/fb_auto_posts/strategy.py']:
        dest=folder/'tag'/rel
        if not dest.exists():dest.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(SOURCE/rel,dest)
    result=subprocess.run([sys.executable,'-m','unittest','tests.test_x_meta_random','tests.test_x_batch_material_limit','scripts.test_x_auto_post_validation','scripts.test_x_post_auto_template_bridge','-q'],cwd=folder/'tag',capture_output=True,text=True,timeout=120)
    (folder/'tests.txt').write_text(result.stdout+result.stderr)
    assert result.returncode==0,'candidate_tests_failed:'+str(folder/'tests.txt')
    for name,initializer in [('auto','from features.x_auto_posts.core import XAutoPostStore; XAutoPostStore(path)'),('posts','from features.x_posts.service import XPostStore; XPostStore(path)')]:
        db=folder/(name+'-rehearsal.sqlite3');shutil.copy2(folder/(name+'-before.sqlite3'),db)
        code='''import contextlib,hashlib,json,sqlite3,sys
path=sys.argv[1]
def snapshot(columns=None):
 with contextlib.closing(sqlite3.connect(path)) as c:
  if columns is None:
   tables=[r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
   columns={t:[r[1] for r in c.execute('PRAGMA table_info('+t+')')] for t in tables}
  return columns,{t:hashlib.sha256(repr(sorted(c.execute('SELECT '+','.join('"'+x+'"' for x in cols)+' FROM "'+t+'"').fetchall(),key=repr)).encode()).hexdigest() for t,cols in columns.items()}
columns,before=snapshot()
INITIALIZE
assert snapshot(columns)[1]==before,'schema_changed_existing_business_facts'
INITIALIZE
assert snapshot(columns)[1]==before,'second_schema_changed_existing_business_facts'
print(json.dumps({'preserved_tables':len(columns),'repeat_safe':True}))
'''.replace('INITIALIZE',initializer)
        info['rehearsal_'+name]=json.loads(run(sys.executable,'-c',code,db,cwd=folder/'tag',timeout=120))
    # The actual enabled template configurations run only on an isolated copy.
    # Account availability is stubbed; this proves scheduling, not post success.
    db=folder/'next-day-rehearsal.sqlite3';shutil.copy2(folder/'auto-before.sqlite3',db)
    code='''import contextlib,datetime as dt,json,socket,sqlite3,sys
from unittest.mock import patch
from features.x_auto_posts.core import XAutoPostStore
from features.x_auto_posts.service import XAutoPostService
from features.x_auto_posts.publisher import AutoLiveGates
from scripts.test_x_auto_post_service import FakeSelector,FakeExecutor
now=dt.datetime.fromisoformat(sys.argv[2]+'T00:00:00+08:00')
store=XAutoPostStore(sys.argv[1],now_fn=lambda:now)
with store._transaction() as c:
 c.execute('UPDATE social_random_policy SET effective_date=?',(sys.argv[2],))
 before_tasks={r[0]:tuple(r) for r in c.execute('SELECT * FROM x_auto_task')}
 before_runs={r[0]:tuple(r) for r in c.execute('SELECT * FROM x_auto_run')}
class Accounts:
 def verify_account(self,account_id,**kwargs):
  return dict(id=int(account_id),status='active',publish_approved=True,publish_eligible=True,drama_language='en')
service=XAutoPostService(store,Accounts(),FakeSelector(),FakeExecutor(AutoLiveGates(True,True,True)),now_fn=lambda:now,runner_kick_path='')
results=[]
with patch('socket.socket.connect',side_effect=AssertionError('rehearsal_network_forbidden')),patch('features.x_growth_profile.store.publish_profile_context',return_value={}):
 for template in store.list_templates(enabled=True):
  if template.config['schedule']['mode']!='random':continue
  runs=service._create_target_day(template,sys.argv[2])
  tasks=[task for rid in runs for task in store.list_tasks(run_id=rid)]
  count=int(template.config['schedule']['daily_count'])
  assert len(runs)==count and len(tasks)==len(template.config['account_ids'])*count
  for account in template.config['account_ids']:
   times=sorted(dt.datetime.fromisoformat(t.scheduled_at_utc) for t in tasks if t.account_id==account)
   assert all(t.minute!=0 for t in times)
   assert all((b-a).total_seconds()>=3600 for a,b in zip(times,times[1:]))
  assert all(t.status=='pending' for t in tasks)
  assert service._create_target_day(template,sys.argv[2])==[]
  results.append(dict(template_id=template.id,version=template.version,accounts=len(template.config['account_ids']),batches=len(runs),tasks=len(tasks),distinct_times=len({t.scheduled_at_utc for t in tasks})))
with store._transaction() as c:
 assert all(tuple(r)==before_tasks[r[0]] for r in c.execute('SELECT * FROM x_auto_task') if r[0] in before_tasks)
 assert all(tuple(r)==before_runs[r[0]] for r in c.execute('SELECT * FROM x_auto_run') if r[0] in before_runs)
print(json.dumps(dict(templates=results,old_tasks_unchanged=len(before_tasks),old_runs_unchanged=len(before_runs),external_calls=0)))
'''
    info['next_day_rehearsal']=json.loads(run(sys.executable,'-c',code,db,effective,cwd=folder/'tag',timeout=120))
    info['candidate_image']=runtime_image(folder/'tag')
    info['status']='prepared';save(folder/'manifest.json',info)
    print(json.dumps({k:info[k] for k in ('status','commit','effective_date','rehearsal_auto','rehearsal_posts','next_day_rehearsal')}),flush=True)


def wait_stopped(unit):
    tick=0
    while show(unit,'MainPID')!='0' or show(unit)=='deactivating':
        if tick%6==0: print(json.dumps({'waiting_for_accepted_work':unit}),flush=True)
        time.sleep(5);tick+=1


def stop_gracefully(unit):
    if unit=='x-tag-post.service':
        assert 'pipeline_service_drain.py' in show(unit,'ExecStop'), 'native_upload_drain_missing'
    run('systemctl','stop','--no-block',unit);wait_stopped(unit)


def restore_states(states):
    for unit,state in states.items():
        if state=='active':run('systemctl','start',unit)
    mismatches={u:show(u) for u,s in states.items() if s=='active' and show(u)!='active'}
    assert not mismatches, 'trigger_restore_failed:'+json.dumps(mismatches)


def apply(folder, reverse=False):
    info=json.loads((folder/'manifest.json').read_text())
    assert info['status'] in ('prepared','active','rolled_back')
    # A deployment-only fix may reuse an already-tested, identical candidate.
    deployer_commit=verify_source(SOURCE,'HEAD')
    for rel in TAG_FILES + STATIC:
        assert sha(SOURCE/rel)==sha(folder/'tag'/rel),'deployer_runtime_differs_from_tested_candidate:'+rel
    info['deployment_source']=str(SOURCE);info['deployment_commit']=deployer_commit
    action='rollback' if reverse else 'apply'
    if reverse:
        with contextlib.closing(sqlite3.connect(AUTO_DB.as_uri()+'?mode=ro',uri=True)) as c:
            if c.execute("SELECT 1 FROM sqlite_master WHERE name='social_random_day'").fetchone() and c.execute('SELECT 1 FROM social_random_day LIMIT 1').fetchone():
                raise RuntimeError('frozen_channel_plans_exist_keep_compatible_consumers_and_forward_fix')
    expected=folder/'tag' if reverse else Path(info['tag_before'])
    assert TAG.resolve()==expected.resolve(), 'tag_runtime_pointer_changed'
    assert OWNER.resolve()==Path(info['owner_before']), 'ordinary_runtime_pointer_changed'
    if not reverse:assert runtime_image(TAG.resolve())==info['tag_image'],'parallel_runtime_change_restage_required'
    if not reverse:assert runtime_image(folder/'tag')==info['candidate_image'],'candidate_runtime_changed'
    for lane,live in [('tag',TAG),('owner',OWNER)]:
        for rel,hashes in info['files'][lane].items():
            assert sha(live/rel)==hashes['after' if reverse else 'before'],'runtime_file_changed:'+lane+':'+rel
    for name,hashes in info['static'].items():
        assert sha(name)==hashes['after' if reverse else 'before'],'public_asset_changed:'+name
    for unit,db in [('x-tag-auto.service',AUTO_DB),('x-tag-post.service',POST_DB)]:
        as_service(unit,sys.executable,'-c','import sqlite3,sys; c=sqlite3.connect(sys.argv[1]); c.execute("BEGIN IMMEDIATE"); c.rollback(); c.close()',db)
    before=folder/(action+'-schedulers-before.json')
    run(sys.executable,HEALTH,'snapshot','--lane','x','--output',before)
    triggers=['x-tag-auto-runner.timer','x-tag-auto-runner.path','x-tag-auto-scheduler.timer',
              'x-tag-manual.timer','x-tag-pool.timer','x-tag-selection-watchdog.timer']
    # Only tag publisher consumers are affected by its code pointer. Ordinary
    # X's post owner, other platforms and shared workers stay active.
    triggers += ['x-auto-post-scheduler.timer']
    states={u:show(u) for u in dict.fromkeys(triggers)};save(folder/(action+'-triggers.json'),states)
    original_pids={u:show(u,'MainPID') for u in ('x-tag-auto.service','x-tag-post.service','x-auto-post-service.service')}
    switched=False
    try:
        for unit,state in states.items():
            if state=='active':run('systemctl','stop',unit)
        for unit in ('x-tag-auto-runner.service','x-tag-auto-scheduler.service','x-tag-manual.service','x-tag-pool.service','x-tag-selection-watchdog.service','x-auto-post-scheduler.service'):
            wait_stopped(unit)
        # Existing native uploads finish under the installed continuity barrier.
        stop_gracefully('x-tag-post.service')
        stop_gracefully('x-tag-auto.service')
        stop_gracefully('x-auto-post-service.service')
        if not reverse:
            assert runtime_image(TAG.resolve())==info['tag_image'],'parallel_runtime_change_restage_required'
            backup(AUTO_DB,folder/'auto-cutover.sqlite3');backup(POST_DB,folder/'posts-cutover.sqlite3')
            code='''import sqlite3,sys
from features.x_auto_posts.core import XAutoPostStore
from features.x_auto_posts import target_schedule
XAutoPostStore(sys.argv[1])
with sqlite3.connect(sys.argv[1]) as c:
 if c.execute('SELECT 1 FROM social_random_day LIMIT 1').fetchone():raise RuntimeError('unexpected_existing_target_plans')
 c.execute('UPDATE social_random_policy SET effective_date=? WHERE policy IN (?,?)',(sys.argv[2],target_schedule.ROLLOUT,'target_midnight_v1'))
'''
            as_service('x-tag-auto.service',sys.executable,'-c',code,AUTO_DB,info['effective_date'],cwd=folder/'tag',timeout=120)
            as_service('x-tag-post.service',sys.executable,'-c','import sys; from features.x_posts.service import XPostStore; XPostStore(sys.argv[1])',POST_DB,cwd=folder/'tag',timeout=120)
        # The selection I/O/metric wrapper stays installed; only its explicit
        # import base follows the new reviewed runtime.
        if reverse:
            if info['dropin_before'] is None:DROPIN.unlink()
            else:DROPIN.write_text(info['dropin_before'])
        else:
            DROPIN.write_text('[Service]\nEnvironment=X_TAG_SELECTION_BASE=/opt/x-tag-publisher/current\n')
        destination=Path(info['tag_before']) if reverse else folder/'tag'
        temp=TAG.with_name('current.channel-random-'+str(os.getpid()));temp.symlink_to(destination,target_is_directory=True);temp.replace(TAG)
        switched=True
        for rel,hashes in info['files']['owner'].items():
            target=OWNER/rel
            if reverse and hashes['before'] is None:
                target.unlink()
            else:atomic_copy(folder/('before/owner' if reverse else 'owner')/rel,target)
        for name,hashes in info['static'].items():
            atomic_copy(Path(hashes['backup']) if reverse else SOURCE/hashes['source'],Path(name))
        run('systemctl','daemon-reload')
        run('systemctl','start','x-tag-post.service',timeout=120);health(8821)
        run('systemctl','start','x-tag-auto.service',timeout=120);health(18843)
        run('systemctl','start','x-auto-post-service.service',timeout=120);health(18833)
        assert Path('/proc',show('x-tag-post.service','MainPID'),'cwd').resolve()==destination
        assert Path('/proc',show('x-tag-auto.service','MainPID'),'cwd').resolve()==destination
        info['status']='rolled_back' if reverse else 'active'
        info[action+'_pids']={u:{'before':p,'after':show(u,'MainPID')} for u,p in original_pids.items()}
        save(folder/'manifest.json',info)
    finally:
        # A stopped service is never left down after a failed pre-switch check.
        for unit,pid in original_pids.items():
            if pid!='0' and show(unit,'MainPID')=='0':run('systemctl','start',unit,timeout=120)
        restore_states(states)
        run(sys.executable,HEALTH,'restore','--baseline',before,'--wait-seconds','25','--output',folder/(action+'-schedulers-after.json'),timeout=45)
    print(json.dumps({'status':info['status'],'effective_date':info['effective_date'],'pids':info.get(action+'_pids')}),flush=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=('stage','apply','rollback'))
    parser.add_argument('--folder',type=Path,required=True)
    parser.add_argument('--effective-date',default='2026-12-09')
    args=parser.parse_args();folder=args.folder.resolve()
    assert folder.is_relative_to(DATA), 'data_disk_path_required'
    stage(folder,args.effective_date) if args.action=='stage' else apply(folder,args.action=='rollback')
