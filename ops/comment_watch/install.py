"""First install. Scope changes are additive override files, never replacements of publisher secrets."""
import sys,os,json,time,shutil,sqlite3,pwd,subprocess as sp
from urllib.parse import urlsplit,urlunsplit,parse_qs,urlencode
from pathlib import Path
from rules import INITIAL
from engine import atomic,LANES,BASE,POLICY,source

SRC=Path(__file__).resolve().parent
OPT=Path('/opt/comment-watch')
LIVE=OPT/'current'
HTML=Path('/usr/share/nginx/html')
APP=Path('/root/drama_material_service')
NAV=HTML/'navigation.json'
UNITS=Path('/etc/systemd/system')
NG=Path('/etc/nginx/default.d/comment-watch.conf')
BACK=BASE/'backup'
WATCH='comment-watch'
OWN={'web':WATCH,'fb':'root','youtube':'root','x':'x-post-automation','tt':'tt-accounts'}
AUTH={'x':'x-post-automation','tt':'tt-accounts'}
FILES={'fb':['/etc/fb-auto-post.env'],'youtube':[str(APP/'.env'),'/etc/drama-synthesis/cpu.env','/etc/youtube-auto-publish.env'],
       'x':['/etc/x-post-automation.env','/etc/pipeline-native-x.env','/etc/ads-ai-storage/x-post-automation.service.env'],
       'tt':['/etc/tt-accounts.env'],'web':[]}
CHECK='/opt/publish-scheduler-health/current/scripts/publish_scheduler_health.py'
def run(*args):
    sp.run(list(map(str,args)),check=True)
def output(*args):
    return sp.check_output(list(map(str,args)),text=True).strip()
def setup_dir(p,owner,mode=0o2750):
    p.mkdir(parents=True,exist_ok=True)
    shutil.chown(p,user=owner,group=WATCH)
    p.chmod(mode)
def unit(lane):
    return 'comment-watch-'+lane+'.service'
def extra(lane):
    return UNITS/(AUTH[lane]+'.service.d')/'zzzzzzzz-comment-watch.conf'
def scopefile(lane):
    return BACK/(lane+'-scope.env')
def current_env(unit):
    pid=output('systemctl','show',unit,'--property=MainPID','--value')
    return dict(a.split('=',1) for a in Path('/proc/'+pid+'/environ').read_bytes().decode().split('\0') if '=' in a)
def override(lane):
    d=current_env(AUTH[lane])
    if lane=='x':
        k='X_OAUTH_SCOPES'
        v=' '.join(dict.fromkeys(d[k].split()+['tweet.moderate.write']))
    else:
        k='TT_ACCOUNTS_AUTHORIZATION_URL'
        u=urlsplit(d[k])
        if u.hostname!='www.tiktok.com':raise ValueError("TikTok authorization host")
        q=parse_qs(u.query,keep_blank_values=True)
        q['scope']=[','.join(dict.fromkeys(q['scope'][0].split(',')+['comment.list','comment.list.manage','video.list']))]
        v=urlunsplit(u._replace(query=urlencode(q,doseq=True)))
    if '\n' in v or "'" in v:raise ValueError("scope value")
    return k,v

def service(lane):
    env=['EnvironmentFile='+v for v in FILES[lane]]
    if lane in AUTH:env.append('EnvironmentFile='+str(scopefile(lane)))
    if lane=='tt':env.append("Environment=PYTHONPATH=/opt/tt-accounts/current:/opt/tiktok-review/dependencies")
    if lane=='web':env+=['ProtectHome=yes','ReadOnlyPaths='+str(BASE),'ReadWritePaths='+str(BASE/'policy')]
    cmd="web.py" if lane=='web' else "run.py "+lane
    return (SRC/"service.in").read_text().replace("@LANE@",lane).replace("@USER@",OWN[lane]).replace("@ENV@","\n".join(env)).replace("@EXEC@",cmd)

def copy_file(p,body,mode=0o644):
    tmp=p.with_name(p.name+'.cwtmp')
    tmp.write_bytes(body)
    tmp.chmod(mode)
    os.replace(tmp,p)

def prep():
    if output("findmnt","-no","UUID","/mnt/data-disk")!="3e8ac4e8-7770-456d-9e89-2ec5dd405fa8":raise RuntimeError('data disk')
    if not sp.call(['getent','passwd',WATCH],stdout=sp.DEVNULL)==0:
        run('useradd','--system','--no-create-home','--user-group','--shell','/sbin/nologin',WATCH)
    BASE.mkdir(exist_ok=True);BASE.chmod(0o755)
    BACK.mkdir(exist_ok=True,mode=0o700)
    OPT.mkdir(exist_ok=True)
    setup_dir(BASE/'policy',WATCH)
    for lane in LANES:setup_dir(BASE/lane,OWN[lane])
    if not POLICY.exists():
        now=int(time.time())
        atomic(POLICY,{"start":now,"version":1,"updated":now,"domains":sorted(INITIAL),"by":"初始配置"})
        shutil.chown(POLICY,user=WATCH,group=WATCH)
    # Stage only. Dry checks use service identities and perform no moderation.
    if LIVE.exists() and LIVE.resolve()!=SRC:raise RuntimeError("existing release")
    if not LIVE.exists():LIVE.symlink_to(SRC)
    for lane in AUTH:
        if extra(lane).exists():raise RuntimeError('scope override already installed')
        k,v=override(lane)
        copy_file(scopefile(lane),(k+"='"+v+"'\n").encode(),0o600)
    for lane in OWN:
        path=UNITS/unit(lane)
        if path.exists() and path.read_text()!=service(lane):raise RuntimeError('unit already installed')
        copy_file(path,service(lane).encode())
    run("systemctl","daemon-reload")

def dry(lane):
    cmd=['systemd-run','--wait','--pipe','--collect','--quiet','--unit','cw-check-'+lane,
         '--uid='+OWN[lane],'-p','SupplementaryGroups=comment-watch','-p','WorkingDirectory='+str(LIVE),
         '-p','UMask=0027']
    for f in FILES[lane]:cmd.extend(['-p','EnvironmentFile='+f])
    if lane in AUTH:cmd.extend(['-p','EnvironmentFile='+str(scopefile(lane))])
    if lane=='tt':cmd.append('--setenv=PYTHONPATH=/opt/tt-accounts/current:/opt/tiktok-review/dependencies')
    run(*cmd,'/usr/bin/python3','-B','run.py',lane,'--dry')

def switch(lane,rollback=False):
    name=AUTH[lane]
    conf=extra(lane)
    tag=lane+('-restore' if rollback else '')
    before=BACK/(tag+'-before.json')
    run('python3',CHECK,'snapshot','--lane',lane,'--output',before)
    if lane=='tt':
        # Do not interrupt manual queue submissions, publisher RPCs or OAuth callbacks.
        for _ in range(90):
            with source('/mnt/data-disk/tt-accounts/state/accounts.sqlite3') as c:
                active=c.execute("select count(*) from manual_targets where state in ('queued','sending')").fetchone()[0]
            if not active and not output("ss","-Htn","state","established","sport","=" ,":18981"):break
            time.sleep(2)
        else:raise RuntimeError('tt-accounts busy')
    if rollback:conf.unlink(missing_ok=True)
    else:
        if conf.exists():raise RuntimeError("already switched")
        k,v=override(lane)
        if scopefile(lane).read_text()!=k+"='"+v+"'\n":raise ValueError("base OAuth settings changed")
        conf.parent.mkdir(exist_ok=True)
        copy_file(conf,("[Service]\nEnvironmentFile="+str(scopefile(lane))+"\n").encode())
    run("systemctl","daemon-reload")
    try:
        run("systemctl","restart",name)
        if not rollback:
            # A Type=simple job can return while the new process is still in exec().
            for _ in range(40):
                try:
                    if current_env(name).get(k)==v:break
                except FileNotFoundError:pass
                time.sleep(.25)
            else:raise RuntimeError('scope not applied')
    finally:
        run('python3',CHECK,'restore','--baseline',before,'--wait-seconds','25','--output',BACK/(tag+'-after.json'))

def nav(add):
    original=NAV.read_bytes()
    groups=json.loads(original.decode("utf-8-sig"))
    group=next(g for g in groups if g["key"]=="social_reports")
    item={"key":"commentWatch","label":"评论巡检","description":"查看链接屏蔽记录与域名白名单","kind":"page","href":"/comment-watch.html","module":"social_analytics","enabled":True,"order":18}
    if add:
        if any(i["key"]=="commentWatch" for g in groups for i in g["items"]):raise RuntimeError('entry exists')
        (BACK/'navigation.json').write_bytes(original)
        group["items"].append(item)
    else:group["items"]=[i for i in group['items'] if i!=item]
    if original!=NAV.read_bytes():raise RuntimeError('concurrent navigation change')
    copy_file(NAV,(json.dumps(groups,ensure_ascii=False,indent=2)+'\n').encode(),NAV.stat().st_mode&0o777)

def assets():
    for ext in ('html','js','css'):
        name='comment-watch.'+ext
        for base in (HTML,APP/'static'):yield base/name,SRC/name
    yield NG,SRC/NG.name

def restage():
    if (BACK/'activated').exists():raise RuntimeError("already active")
    if not LIVE.is_symlink() or LIVE.resolve().parent!=SRC.parent:raise RuntimeError("unexpected release")
    for lane in OWN:
        if (UNITS/unit(lane)).read_text()!=service(lane):raise RuntimeError("unit changed")
    tmp=OPT/('candidate-'+SRC.name)
    tmp.symlink_to(SRC)
    os.replace(tmp,LIVE)

def switch_rules(undo=False,history=False,progress=False,prose=False,words=False):
    # The rules are imported by the web preview and all four lanes.
    # Swap only those services. SIGTERM lets any current account finish first.
    prior=SRC.parent/'8bd19a3e706c83f7b7402ac83ec4346736791bdf'
    if history:prior=SRC.parent/'0c2f9c46e683aabf18c496e7f696c66411db541a'
    if progress:prior=SRC.parent/'2f39acd87537584c09c318934faf92e5c9d37ac7'
    if prose:prior=SRC.parent/'75fbbafb797fc910ac9326470e042f8473f110f0'
    if words:prior=SRC.parent/'4f7adc95dac1ce144a76b7d062211dc874a82eaa'
    current,target=(SRC,prior) if undo else (prior,SRC)
    if not LIVE.is_symlink() or LIVE.resolve()!=current:raise RuntimeError("release mismatch")
    if not (BACK/'activated').exists():raise RuntimeError("not active")
    for p in current.iterdir():
        if (prose or words) and p.name=='receipts.py':continue
        if progress and p.name in ('comment-watch.js','web.py','receipts.py','restore_prose.py'):continue
        if history and p.name in ('engine.py','youtube.py','backfill.py','launch_sweep.py','restore_prose.py','receipts.py'):continue
        if p.is_file() and p.name not in ('rules.py','test_watch.py','install.py'):
            if p.read_bytes()!=(target/p.name).read_bytes():raise RuntimeError("unrelated change")
    if progress:
        name='comment-watch.js'
        paths=(HTML/name,APP/'static'/name)
        if any(p.read_bytes()!=(current/name).read_bytes() for p in paths):raise RuntimeError("asset drift")
        if not undo:copy_file(BACK/'live-20261221'/'previous.js',(current/name).read_bytes(),0o600)
        for p in paths:copy_file(p,(target/name).read_bytes())
    tmp=OPT/('rules-'+target.name)
    tmp.symlink_to(target)
    os.replace(tmp,LIVE)
    run('systemctl','restart',*[unit(x) for x in OWN])
    for lane in OWN:
        for _ in range(30):
            pid=output("systemctl","show",unit(lane),"--property=MainPID","--value")
            if (Path("/proc")/pid/"cwd").resolve()==target:break
            time.sleep(.25)
        else:raise RuntimeError("worker release mismatch")
    print("running",target.name,"start",json.loads(POLICY.read_text())["start"])

def activate():
    if LIVE.resolve()!=SRC:raise RuntimeError("release mismatch")
    if any(path.exists() for path,_ in assets()):raise RuntimeError("asset already present")
    for path,src in assets():copy_file(path,src.read_bytes())
    run('nginx','-t')
    p=json.loads(POLICY.read_text())
    if p['version']!=1 or (BACK/'activated').exists():raise ValueError('already activated')
    p['start']=p['updated']=int(time.time())+1
    atomic(POLICY,p)
    shutil.chown(POLICY,user=WATCH,group=WATCH)
    (BACK/'activated').write_text(str(p['start']))
    run("systemctl","enable","--now",*[unit(x) for x in OWN])
    run('systemctl','reload','nginx')
    nav(True)
    print('start',p['start'])

def rollback():
    run('systemctl','disable','--now',*[unit(x) for x in OWN])
    if (BACK/'navigation.json').exists():nav(False)
    for path,src in assets():
        if path.exists() and path.read_bytes()==src.read_bytes():path.unlink()
    run('nginx','-t')
    run('systemctl','reload','nginx')
    for lane in AUTH:
        if extra(lane).exists():switch(lane,True)
    for lane in OWN:
        p=UNITS/unit(lane)
        if p.exists() and p.read_text()==service(lane):p.unlink()
    run('systemctl','daemon-reload')

if __name__=="__main__":
    if sys.argv[1]=="prepare":prep()
    elif sys.argv[1]=="restage":restage()
    elif sys.argv[1]=="switch-rules":switch_rules()
    elif sys.argv[1]=="restore-rules":switch_rules(True)
    elif sys.argv[1]=="update-history":switch_rules(history=True)
    elif sys.argv[1]=="restore-history":switch_rules(True,True)
    elif sys.argv[1]=="progress":switch_rules(progress=True)
    elif sys.argv[1]=="restore-progress":switch_rules(True,progress=True)
    elif sys.argv[1]=="prose":switch_rules(prose=True)
    elif sys.argv[1]=="restore-prose":switch_rules(True,prose=True)
    elif sys.argv[1]=="words":switch_rules(words=True)
    elif sys.argv[1]=="restore-words":switch_rules(True,words=True)
    elif sys.argv[1]=="dry":dry(sys.argv[2])
    elif sys.argv[1]=="oauth":switch(sys.argv[2])
    elif sys.argv[1]=="activate":activate()
    elif sys.argv[1]=="rollback":rollback()
    else:raise ValueError("bad command")
