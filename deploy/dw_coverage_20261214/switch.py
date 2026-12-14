import os,sys,time,json,sqlite3,urllib.request,pathlib,subprocess,hashlib,datetime
from pathlib import Path
root=Path(__file__).resolve().parent
os.chdir(root)
manifest=json.loads((root/'manifest-2cc17e7f-39621513.json').read_text())
lane=sys.argv[1]
action=sys.argv[2]
assert action in ('activate','rollback')
config=manifest[lane]
src=Path(config['live'])
dst=root/(lane+'-'+config['sha'][:8])
if action=='rollback':
    src,dst=dst,src
link=Path(config['link'])
service,port={'x':('x-tag-auto.service',18843),'fb':('fb-auto-post-service.service',18835)}[lane]
health='/opt/publish-scheduler-health/current/scripts/publish_scheduler_health.py'
stamp=lane+'-'+action+'-'+datetime.datetime.now().strftime('%H%M%S')
before=stamp+'-before.json'
after=stamp+'-after.json'
assert link.is_symlink() and link.resolve()==src and dst.is_dir()
for p,(old,new) in config['files'].items():
    for now,sha in [(src,old),(dst,new)] if action=='activate' else [(src,new),(dst,old)]:
        file=now/p
        assert not file.is_symlink()
        assert (hashlib.sha256(file.read_bytes()).hexdigest() if file.is_file() else None)==sha, str(file)
def cli(*args):
    return subprocess.check_output(args,text=True).strip()
def active(s):
    return cli('systemctl','show',s,'-p','ActiveState','--value')
def pid():
    return int(cli('systemctl','show',service,'-p','MainPID','--value'))
def healthy():
    with urllib.request.urlopen(f'http://127.0.0.1:{port}/health',timeout=4) as reply:
        data=json.load(reply)
    return data.get('ok') is True
def report(op,path,*args):
    with open(path+'.log','w') as out:
        rc=subprocess.call(['python3',health,op,'--lane',lane,'--output',str(root/path),*args],stdout=out,stderr=subprocess.STDOUT)
    val=json.load(open(path))
    print(op,path,'rc',rc,'issues',[(x['unit'],x['code']) for x in val.get('checks', []) if not x['ok']],flush=True)
    return val
def linkto(to):
    tmp=link.with_name('dw-'+stamp+'.new')
    tmp.symlink_to(to,target_is_directory=True)
    os.replace(tmp,link)
def restart(to):
    previous=pid()
    subprocess.check_call(['systemctl','restart',service],timeout=150)
    end=time.monotonic()+42
    while time.monotonic()<end:
        try:
            p=pid()
            if p and p!=previous and Path('/proc/'+str(p)+'/cwd').resolve()==to and healthy():
                print(service,previous,'->',p,'healthy',to,flush=True)
                return
        except Exception: pass
        time.sleep(1)
    raise RuntimeError('service not ready '+service)
def read(sql):
    file={'x':'/mnt/data-disk/x-tag-publisher/auto/x-auto-post.sqlite3','fb':'/mnt/data-disk/fb-auto-post-publisher/fb-auto-post.sqlite3'}[lane]
    conn=sqlite3.connect('file:'+file+'?mode=ro',uri=True,timeout=5)
    try:
        conn.execute('PRAGMA query_only=ON')
        return conn.execute(sql).fetchone()[0]
    finally:conn.close()
def delegated_preparation():
    if lane!='fb': return False
    # The legacy prepare client polls for 30 min even when this RPC returns
    # dispatch_queued before any native claim. Verify the actual process flag
    # and handoff path. Do not interrupt the coordinator or its workers.
    flag=b'PIPELINE_FB_DISPATCH_ENABLED=1'
    if flag not in Path('/proc/'+str(pid())+'/environ').read_bytes().split(bytes([0])):return False
    gate=(src/'features/pipeline_dispatch/legacy_admission.py').read_text()
    return ('"/internal/fb-video-publish/prepare-next"' in gate and '"no_claim": True' in gate
            and 'handoff("fb", parsed.path)' in (src/'features/fb_auto_posts/service.py').read_text())
delegated=delegated_preparation()
def in_flight():
    if cli('ss','-Htn','state','established',f'( sport = :{port} )'): return True
    if lane=='x':
        return bool(read("SELECT COUNT(*) FROM x_auto_task WHERE status='selecting'"))
    owned="SELECT COUNT(*) FROM fb_auto_task WHERE status='running'"
    if delegated: owned+=" AND COALESCE(lease_owner,'') NOT LIKE 'pipeline:%'"
    return bool(read(owned) or
                read("SELECT COUNT(*) FROM fb_auto_due_slot WHERE status='preparing'"))
def check_rollback():
    if action!='rollback': return
    if lane=='fb':
        assert not read("""SELECT count(*) FROM fb_auto_mobo_wait w JOIN fb_auto_mobo_plan p ON w.run_id=p.run_id
                         WHERE json_extract(p.plan_json,'$.policy')='dw_prelaunch_v1'"""),'wait for DW held slots before rolling back'
    else:
        assert not read("""SELECT count(*) FROM x_auto_task WHERE status IN ('selecting','retry_wait','pending')
                     AND error_code LIKE 'x_dw_%'"""),'wait for DW held slots before rolling back'
check_rollback()
assert active(service)=='active' and healthy()
pre=report('check',stamp+'-status.json')
baseline=report('snapshot',before)
assert service in baseline['states'] and baseline['states'][service]['ActiveState']=='active'
if lane=='x':
    ones=['x-tag-auto-scheduler','x-tag-auto-runner','x-tag-selection-watchdog']
    daemons=[]
else:
    required=cli('systemctl','show',service,'-p','RequiredBy','--value').split()
    ones=[s[:-8] for s in required if s.endswith('.service') and cli('systemctl','show',s,'-p','Type','--value')=='oneshot']
    daemons=[s for s in required if s.endswith('.service') and s[:-8] not in ones and active(s)=='active']
timers=sorted({unit for s in ones for unit in cli('systemctl','show',s+'.service','-p','TriggeredBy','--value').split()
               if unit.endswith('.timer') and active(unit)=='active'})
print('prior services',daemons,'active timers',timers,flush=True)
def idle():
    return all(active(u+'.service') in ('inactive','failed') for u in ones) and not in_flight()
switched=False
try:
    if delegated and 'fb-video-publish-prepare.timer' in timers:
        print('Quiesce the delegated no-claim preparation poller', flush=True)
        subprocess.check_call(['systemctl','stop','fb-video-publish-prepare.timer'])
        if active('fb-video-publish-prepare.service') in ('activating','active'):
            assert delegated_preparation()
            subprocess.check_call(['systemctl','stop','fb-video-publish-prepare.service'],timeout=20)
    deadline=time.monotonic()+180
    while not idle():
        if time.monotonic()>=deadline: raise RuntimeError('did not find an idle interval')
        time.sleep(2)
    if timers:subprocess.check_call(['systemctl','stop',*timers])
    until=time.monotonic()+25
    while not idle():
        if time.monotonic()>=until:raise RuntimeError('busy, unchanged')
        time.sleep(1)
    check_rollback()
    assert link.resolve()==src
    linkto(dst)
    switched=True
    restart(dst)
except Exception:
    if switched and link.resolve()==dst:
        linkto(src)
        restart(src)
    raise
finally:
    for unit in daemons + timers:
        if active(unit)!='active':
            subprocess.run(['systemctl','start',unit],timeout=40,check=False)
    post=report('restore',after,'--baseline',str(root/before),'--wait-seconds','25')
    issues=[(x['unit'],x['code']) for x in post['checks'] if not x['ok'] and x['unit'] not in
            {t['unit'] for t in pre['checks'] if not t['ok']}]
    print('new findings',issues,'restore errors',post.get('restore_errors'),flush=True)
    assert not issues and not post.get('restore_errors')
    assert all(active(u)=='active' for u in [service]+daemons+timers)
assert link.resolve()==dst and healthy()
print('checked',service,'pid',pid(),'target',dst,'before',before,'after',after)
