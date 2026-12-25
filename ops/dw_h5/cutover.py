"""Hand over only public-link upstreams; preserve in-flight redirects and immutable IDs."""
from pathlib import Path
import subprocess,sys,os,shutil,tempfile,time,urllib.request,json,hashlib
from contextlib import contextmanager
BASE=Path('/mnt/data-disk/dw-h5-20261225')
MAIN=Path('/mnt/data-disk/ai-public-links')
SERVICE='ai-public-links.service'
SPARE='dw-h5-bridge.service'
FILES=[Path('/etc/nginx/conf.d/gy.g2flow.com.conf')]+[Path('/etc/nginx/default.d/'+s+'.conf') for s in
    ('x-oauth','ai-public-link-lookup','tt-drama-code-search','yt-landing')]
OLD=(BASE/'backup/links.previous').read_text().strip()
NEW=str(BASE/'links')
def run(*cmd):
    subprocess.run(cmd,check=True)
def put(path,data):
    tmp=path.with_name('.'+path.name+'.dw-h5')
    shutil.copy2(path,tmp)
    tmp.write_bytes(data)
    os.replace(tmp,path)
def rewrite(d):
    if d.count(b'try_files $uri @public_link_miss;')!=1 or d.count(b'location @public_link_miss {')!=1:raise ValueError('unexpected short-link location')
    return d.replace(b'try_files $uri @public_link_miss;',b'try_files $dw_h5_path$uri $uri @public_link_miss;').replace(
        b'location @public_link_miss {',b'location @public_link_miss {\n    proxy_set_header X-DW-Variant $dw_h5_path;')
def phase(a,b):
    for p,v in a.items():
        if p.read_bytes()!=v:raise RuntimeError('drift '+p.name)
    changed=[]
    try:
        for p in a:
            if a[p]!=b[p]:
                put(p,b[p])
                changed.append(p)
        run('nginx','-t')
        run('systemctl','reload','nginx')
        time.sleep(1)
        run('systemctl','is-active','nginx')
    except BaseException:
        for p in changed:
            if p.read_bytes()==b[p]:put(p,a[p])
        run('nginx','-t')
        run('systemctl','reload','nginx')
        raise
def check(port):
    for _ in range(50):
        try:
            with urllib.request.urlopen('http://127.0.0.1:%s/health'%port,timeout=2) as r:
                if json.load(r)['ok']:return
        except Exception:time.sleep(.2)
    raise RuntimeError('upstream health '+str(port))
def drain(port):
    for _ in range(100):
        if not subprocess.check_output(['ss','-Hnt','state','established','sport','=',':'+str(port)]).strip():
            if port!=18968:return
            pid=subprocess.check_output(['systemctl','show','-p','MainPID','--value',SERVICE],text=True).strip()
            tasks=list(Path('/proc',pid,'task').glob('*/wchan'))
            # This host redacts wchan. In CPython 3.9 the sweep sleeps in
            # select(0, ...); the HTTP main thread blocks in poll().
            if len(tasks)==2:
                worker=next((p.parent for p in tasks if p.parent.name!=pid),None)
                if worker and ('sleep' in (worker/'wchan').read_text() or
                        (worker/'syscall').read_text().split()[0] in ('23','35','230')):
                    return
        time.sleep(.25)
    raise RuntimeError('still handling traffic; retain active service')
def activate(path):
    tmp=MAIN/'.current-h5-next'
    os.symlink(path,tmp)
    os.replace(tmp,MAIN/'current')
    run('systemctl','restart',SERVICE)
    check(18968)
def switch(forward,watermark):
    current,desired=(OLD,NEW) if forward else (NEW,OLD)
    if str((MAIN/'current').resolve())!=current:raise RuntimeError('unexpected current release')
    regular={p:p.read_bytes() for p in FILES}
    changed=dict(regular)
    for p in FILES[:2]:
        if forward:
            original=(BASE/'backup/nginx'/p.name).read_bytes()
            if original!=regular[p]:raise RuntimeError('configuration drift')
            changed[p]=rewrite(original)
        else:
            data=regular[p]
            reduced=data.replace(b'try_files $dw_h5_path$uri $uri @public_link_miss;',b'try_files $uri @public_link_miss;').replace(
                b'location @public_link_miss {\n    proxy_set_header X-DW-Variant $dw_h5_path;',b'location @public_link_miss {')
            if data==reduced or rewrite(reduced)!=data:raise RuntimeError('short-link location drift')
            changed[p]=reduced
    if any(v.count(b'127.0.0.1:18968')!=1 for v in regular.values()):raise RuntimeError('unexpected upstream')
    bridge={p:v.replace(b'127.0.0.1:18968',b'127.0.0.1:18969') for p,v in regular.items()}
    check(18968)
    run('systemd-run','--unit='+SPARE,'--property=User=nginx','--property=Group=nginx','--property=UMask=0027',
        '--property=WorkingDirectory='+NEW,'--property=ProtectSystem=strict','--property=ProtectHome=true',
        '--property=ReadWritePaths='+str(MAIN/'state')+' '+str(MAIN/'public'),'--property=NoNewPrivileges=true',
        '--setenv=DW_HANDOVER_PORT=18969','/usr/bin/python3','-Bu','serve.py')
    live=False
    try:
        check(18969)
        phase(regular,bridge)
        live=True
        try:
            drain(18968)
            activate(desired)
            if forward:
                run('runuser','-u','nginx','--','python3','-B',NEW+'/project_h5.py','--after',str(watermark))
            phase(bridge,changed)
            live=False
        except BaseException:
            if str((MAIN/'current').resolve())==desired:activate(current)
            phase(bridge,regular)
            live=False
            raise
    finally:
        if not live:
            drain(18969)
            run('systemctl','stop',SPARE)
    print('live',desired,flush=True)
if __name__=='__main__':
    if sys.argv[1:]==['rollback']:switch(False,0)
    elif len(sys.argv)==3 and sys.argv[1]=='activate':switch(True,int(sys.argv[2]))
    else:raise SystemExit('activate WATERMARK or rollback')
