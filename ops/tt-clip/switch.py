"""Install the TT-only bundle from a checked git archive. Does not write data stores."""
import fcntl, hashlib, json, os, re, shutil, subprocess, sys, time
from pathlib import Path

SRC=Path(__file__).resolve().parents[2]
ROOT=SRC.parent
PRIOR=ROOT/'prior'
BK=ROOT/'backup'
BASE=Path('/mnt/data-disk/tt-resource-discovery')
CODE=(BASE/'code').resolve()
READER=Path('/mnt/data-disk/tt-landing-analytics/current').resolve()
MAP='deploy/nginx/tt-landing-experiment.conf'
NG=Path('/etc/nginx/conf.d/tt-landing-experiment.conf')
STATIC='static/tt-landing-report.js'
FILES=['features/tt_discovery/'+f for f in ('clip_page.py','clip.js','client.js','build.py')]
FILES+=['features/tt_landing/'+f+'.py' for f in ('experiment','collect','outcomes','report')]
TARGETS=[(k,CODE/k) for k in FILES]+[(STATIC,Path(d)/STATIC.split('/')[1]) for d in
            ('/usr/share/nginx/html','/root/drama_material_service/static')]
run=lambda *args:subprocess.run(args,check=True)
out=lambda *args:subprocess.check_output(args,text=True).strip()
def same(a,b):
    return a.is_file() and b.is_file() and a.read_bytes()==b.read_bytes()
def place(raw,dest):
    tmp=dest.with_name('.'+dest.name+'.ttclip-'+str(os.getpid()))
    try:
        tmp.write_bytes(raw)
        if dest.exists():
            st=dest.stat()
            os.chown(tmp,st.st_uid,st.st_gid)
            tmp.chmod(st.st_mode&0o777)
        else:
            tmp.chmod(0o644)
        tmp.replace(dest)
    finally:
        tmp.unlink(missing_ok=True)
def backup(f):
    target=BK/f.relative_to('/')
    if f.exists() and not target.exists():
        target.parent.mkdir(parents=True,exist_ok=True)
        shutil.copy2(f,target)
    return target
def assumptions():
    assert out('findmnt','-no','UUID','--mountpoint','/mnt/data-disk')=='3e8ac4e8-7770-456d-9e89-2ec5dd405fa8'
    assert os.access('/mnt/data-disk',os.W_OK) and shutil.disk_usage('/mnt/data-disk').free>100*1024**2
    assert CODE==READER and CODE.parent==BASE/'releases'
    assert (ROOT/'version').read_text().strip()==out('git','--git-dir='+str(ROOT/'repo.git'),'rev-parse','refs/heads/release')
    for k in ['features/tt_discovery/onelink.js','features/tt_discovery/page.html','features/public_link_ids.py']:
        if not same(CODE/k,SRC/k):raise RuntimeError('Dependency drift: '+k)
def check_before():
    for k,d in TARGETS+[(MAP,NG)]:
        if not same(PRIOR/k,d) and (d.exists() or (PRIOR/k).exists()):
            raise RuntimeError('Changed concurrently: '+str(d))
def stage():
    sys.path.insert(0,str(SRC))
    from features.tt_discovery import clip_page
    current=(BASE/'current').resolve()
    assert current.parent==BASE/'snapshots'
    content=clip_page.bundle()
    name='clip.'+hashlib.sha256(content).hexdigest()[:16]+'.js'
    cfg=json.loads((BASE/'abc-v1.json').read_text())['settings']
    html=current/'html'
    candidates={}
    for a in html.glob('a-*.html'):
        b=a.with_name('b-'+a.name[2:])
        original=a.read_text()
        rendered=clip_page.render(original,'/tt-discovery-assets/'+name,cfg)
        if not b.is_file() or 'id="quickResult"' in rendered or '__TT_VISIT__' not in rendered:
            raise RuntimeError('Unexpected original layout')
        candidates[b]=rendered.encode()
    assert html/'b-other.html' in candidates and html/'b-en.html' in candidates and len(candidates)>=23
    print('Validated current catalog:',current.name,len(candidates),name,flush=True)
    return current, name, content, candidates
def report():
    until=time.monotonic()+30
    while out('ss','-Htn','state','established','( sport = :18946 )'):
        if time.monotonic()>until:raise RuntimeError('Pending report read. Retry after it completes.')
        time.sleep(.15)
    run('systemctl','restart','tt-landing-report')
    for _ in range(60):
        r=subprocess.run(['curl','-s','--max-time','2','-o','/dev/null','-w','%{http_code}',
                          'http://127.0.0.1:18946/api/social-analytics/tt-landing'],capture_output=True,text=True)
        if r.stdout=='401':
            run('systemctl','is-active','tt-landing-report')
            return
        time.sleep(.2)
    raise RuntimeError('Report authentication check failed')
def edge(enable):
    old=PRIOR/MAP if enable else SRC/MAP
    new=SRC/MAP if enable else PRIOR/MAP
    if same(new,NG):return
    if not same(old,NG):raise RuntimeError('TT map changed concurrently')
    place(new.read_bytes(),NG)
    try:
        run('nginx','-t')
        run('systemctl','reload','nginx')
    except Exception:
        place(old.read_bytes(),NG)
        run('nginx','-t');run('systemctl','reload','nginx')
        raise
    print('TT clip split', 'active' if enable else 'stopped',out('date','-Is'),flush=True)
def deploy():
    check_before()
    current,name,content,candidates=stage()
    BK.mkdir(mode=0o700)
    for _,d in TARGETS+[(MAP,NG)]:backup(d)
    for b in candidates:backup(b)
    (BK/'paths.json').write_text(json.dumps({'code':str(CODE),'snapshot':str(current),'asset':name}))
    (BK/'sha256.json').write_text(json.dumps({str(p.relative_to(BK)):hashlib.sha256(p.read_bytes()).hexdigest()
                                    for p in BK.rglob('*') if p.is_file()},indent=2))
    check_before()
    try:
        place(content,BASE/'assets'/name)
        for b,raw in candidates.items():place(raw,b)
        for k,d in TARGETS:place((SRC/k).read_bytes(),d)
        report()
        for k,d in TARGETS:assert same(SRC/k,d)
        assert (BASE/'current').resolve()==current
        assert all(b.read_bytes()==raw for b,raw in candidates.items())
        assert (BASE/'assets'/name).read_bytes()==content
        edge(True)
    except Exception:
        restore()
        raise
def restore():
    if not (BK/'paths.json').exists():raise RuntimeError('No backup')
    edge(False)
    cfg=json.loads((BK/'paths.json').read_text())
    if str(CODE)!=cfg['code']:raise RuntimeError('A different release is active')
    for k,d in TARGETS:
        saved=BK/d.relative_to('/')
        if not same(d,SRC/k) and not same(d,saved) and (d.exists() or saved.exists()):
            raise RuntimeError('Refuse to replace a newer version: '+str(d))
    for k,d in reversed(TARGETS):
        saved=BK/d.relative_to('/')
        if saved.exists():place(saved.read_bytes(),d)
        elif same(d,SRC/k):d.unlink()
    old=Path(cfg['snapshot'])/'html'
    if old.is_dir():
        for saved in (BK/old.relative_to('/')).glob('b-*.html'):
            dest=old/saved.name
            if dest.exists() and cfg['asset'] in dest.read_text():place(saved.read_bytes(),dest)
    report()
if __name__=='__main__':
    action=sys.argv[1]
    if action=='stop':
        # Retain the reader and collector for delayed receipts after ending traffic.
        edge(False)
    else:
        assumptions()
        if action=='preflight':
            check_before();stage()
        elif action in ('apply','restore'):
            with (BASE/'build.lock').open('r') as lock:
                fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
                (deploy if action=='apply' else restore)()
        else:raise SystemExit('preflight | apply | stop | restore')
