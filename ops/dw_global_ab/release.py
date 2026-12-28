"""Cut over only the two public short-link handlers. Retain all receipt mappings."""
import json, os, re, shutil, subprocess, sys, time, urllib.request, hashlib
from pathlib import Path
from datetime import datetime
from split import BASE,SLOT,STOP
HERE=Path(__file__).resolve().parent
ACTIVE=BASE/'current'
EDGE=(Path('/etc/nginx/conf.d/gy.g2flow.com.conf'),Path('/etc/nginx/default.d/x-oauth.conf'))
MAPS=Path('/etc/nginx/conf.d/02-dw-global-20261228.conf')
BACK=BASE/'backup'
ERP=Path('/etc/systemd/system')
OLD=b'    try_files $dw_h5_path$uri $uri @public_link_miss;'
MISS=b'location @public_link_miss {'
INSERT=b"""    recursive_error_pages on;
    error_page 418 = @dwab28;
    if ($dwab_selected) { return 418; }
    add_header Set-Cookie $dwab_cookie always;
"""
INC=('include '+str(ACTIVE/'routes.conf')+';\n').encode()

def run(*args):subprocess.run(args,check=True)
def write(p,data):
    t=p.with_name('.'+p.name+'.ab28')
    if p.exists():shutil.copy2(p,t)
    t.write_bytes(data)
    os.replace(t,p)

def transform(b):
    if b.count(OLD)!=1 or b.count(MISS)!=1 or b'dwab28' in b:raise RuntimeError('unexpected location')
    return b.replace(OLD,INSERT+OLD).replace(MISS,INC+MISS)

def revert(b):
    if b.count(INSERT)!=1 or b.count(INC)!=1:raise RuntimeError('check concurrent config edits')
    return b.replace(INSERT,b'').replace(INC,b'')

def switch(start):
    before={p:p.read_bytes() if p.exists() else None for p in (*EDGE,MAPS)}
    content=(HERE/'maps.conf').read_bytes()
    if start:
        if before[MAPS] is not None or SLOT.exists():raise RuntimeError('already installed')
        after={p:transform(before[p]) for p in EDGE}
        after[MAPS]=content
        for p in EDGE:
            with (BACK/(p.name+'.original')).open('xb') as out:out.write(before[p])
    else:
        if before[MAPS] is None and all(INSERT not in before[p] for p in EDGE):return
        if before[MAPS]!=content:raise RuntimeError('maps changed')
        after={p:revert(before[p]) for p in EDGE}
        after[MAPS]=None
    changed=[]
    try:
        for p,data in after.items():
            if (p.read_bytes() if p.exists() else None)!=before[p]:raise RuntimeError('config drift')
            if data is None:p.unlink()
            else:write(p,data)
            changed.append(p)
        run('nginx','-t')
        run('systemctl','reload','nginx')
        time.sleep(1)
        run('systemctl','is-active','nginx')
    except BaseException:
        for p in changed:
            if before[p] is None:p.unlink(missing_ok=True)
            else:write(p,before[p])
        run('nginx','-t');run('systemctl','reload','nginx')
        raise

def arm():
    if SLOT.exists() or STOP.exists() or not (BASE/'recipient.env').exists():raise ValueError('state')
    with urllib.request.urlopen('http://127.0.0.1:18978/health',timeout=3) as r:assert r.read()==b'OK'
    run('systemctl','is-active','dwab28','dwab28-digest.timer')
    switch(True)
    now=int(time.time())
    end=now+7*86400
    when=datetime.fromtimestamp(end+2).strftime('%Y-%m-%d %H:%M:%S')
    try:
        if (ERP/'dwab28-retire.timer').exists():raise RuntimeError('duplicate timer')
        write(ERP/'dwab28-retire.timer',('[Unit]\nDescription=Finish global split\n[Timer]\nOnCalendar='+when+
            '\nPersistent=true\nAccuracySec=1s\n[Install]\nWantedBy=timers.target\n').encode())
        run('systemctl','daemon-reload')
        run('systemctl','enable','--now','dwab28-retire.timer')
        run('systemctl','is-active','dwab28-retire.timer')
        write(SLOT,json.dumps(dict(start=now,end=end)).encode())
        print('window',SLOT.read_text(),flush=True)
    except BaseException:
        switch(False);raise

def retire():
    if not STOP.exists():write(STOP,json.dumps(dict(at=int(time.time()),reason='retired')).encode())
    switch(False)
    run('systemctl','disable','--now','dwab28.service')
    run('systemctl','disable','--now','dwab28-retire.timer')

if __name__=='__main__':
    {'arm':arm,'retire':retire}[sys.argv[1]]()
