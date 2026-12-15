"""Deploy only the YT sidecar, exact Nginx additions and incremental report panel."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from datetime import datetime,timezone
from assets import assets

REL=Path(__file__).resolve().parents[2]
HERE=REL/'ops/yt-landing'
ROOT=Path('/mnt/data-disk/yt-landing')
LIVE=ROOT/'current'
PUBLIC=[Path('/root/drama_material_service/static'),Path('/usr/share/nginx/html')]
UNITS=Path('/etc/systemd/system')
SYSTEM=['yt-landing.service','yt-landing-routes.timer','yt-landing-collect.timer','yt-landing-outcomes.timer']
JOBS=['yt-landing-'+job+'.service' for job in ('routes','collect','outcomes')]


def run(*args):
    subprocess.run(args,check=True)


def unit(name,command,server=False,reader=False):
    service='''[Unit]
Description=YouTube Shorts landing · %s
After=network.target
RequiresMountsFor=/mnt/data-disk
ConditionPathIsMountPoint=/mnt/data-disk
[Service]
WorkingDirectory=/mnt/data-disk/yt-landing/current
Environment=PYTHONPATH=/mnt/data-disk/tt-resource-discovery/vendor
Group=nginx
UMask=0027
NoNewPrivileges=true
ProtectSystem=strict
PrivateTmp=true
ExecStart=/usr/bin/python3 -B -m features.yt_landing.%s
'''%(name,command)
    if server:
        service+='User=nginx\nRestart=on-failure\nRestartSec=3\nProtectHome=true\n[Install]\nWantedBy=multi-user.target\n'
    else:
        service+='Type=oneshot\nNice=10\nTimeoutStartSec=8min\nReadWritePaths=/mnt/data-disk/yt-landing\n'
        if name=='routes':
            # SQLite mode=ro may need to create its missing WAL/SHM files at the
            # resolved data mount. The published path traverses a storage symlink.
            data=Path('/root/drama_material_service/data/drama_material_jobs.sqlite3').resolve(strict=True).parent
            service+='ReadWritePaths='+str(data)+'\n'
        if reader:
            service+='EnvironmentFile=/etc/tt-drama-featured.env\n'
    return service


def timer(name,delay):
    return '''[Unit]
Description=YouTube landing %s
[Timer]
OnBootSec=2min
OnUnitInactiveSec=%s
AccuracySec=2s
[Install]
WantedBy=timers.target
'''%(name,delay)


def stage():
    targets={}
    for base in PUBLIC:
        browser=assets(*((base/f'social-analytics.{ext}').read_text() for ext in ('html','js')))
        for k,v in browser.items():targets[base/k]=v.encode()
    targets[UNITS/SYSTEM[0]]=unit('public and private UI','server',server=True).encode()
    for name,delay in [('routes','15s'),('collect','5min'),('outcomes','15min')]:
        cmd='routes' if name=='routes' else 'analytics '+name
        targets[UNITS/('yt-landing-'+name+'.service')]=unit(name,cmd,reader=name=='outcomes').encode()
        targets[UNITS/('yt-landing-'+name+'.timer')]=timer(name,delay).encode()
    for path,f in [('conf.d','http'),('default.d','site')]:
        targets[Path('/etc/nginx')/path/'yt-landing.conf']=(HERE/(f+'.conf')).read_bytes()
    return targets


def put(path,body):
    tmp=path.with_name(path.name+'.yt-install')
    tmp.write_bytes(body)
    tmp.chmod(0o644)
    os.replace(tmp,path)


def link(path):
    tmp=ROOT/'.next'
    tmp.unlink(missing_ok=True)
    tmp.symlink_to(path)
    os.replace(tmp,LIVE)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None


# Other owners bump TikTok's script and stylesheet versions in the same HTML.
# Carry only those URL revisions across a verified reverse patch. Any other
# unexpected bytes still stop the rollback before a service or file is touched.
TT_ASSET = re.compile(rb'(/tt-landing-report\.(?:js|css)\?v=)([A-Za-z0-9._-]+)"')


def revert_bytes(row,prior,current):
    def sha(b):
        return None if b is None else hashlib.sha256(b).hexdigest()
    if sha(prior)!=row['before']:
        raise RuntimeError('Invalid backup: '+row['file'])
    if sha(current) in (row['before'],row['after']):
        return prior
    if Path(row['file']).name=='social-analytics.html' and prior and current:
        def copy_refs(target,source):
            refs=dict(TT_ASSET.findall(source))
            return TT_ASSET.sub(lambda m:m[1]+refs.get(m[1],m[2])+b'"',target)
        normalized=copy_refs(current,prior)
        if sha(normalized) in (row['before'],row['after']):
            return copy_refs(prior,current)
    raise RuntimeError('Preserve newer change: '+row['file'])


def reverse_plan(backup,state,active):
    info=json.loads((backup/'manifest.json').read_text())
    if active not in {info['before'],info['release']}:
        raise RuntimeError('Newer deployment already active')
    for n,row in enumerate(info['files']):
        dst=Path(row['file'])
        if dst not in state:
            state[dst]=dst.read_bytes() if dst.is_file() else None
        prior=(backup/str(n)).read_bytes() if row['before'] else None
        state[dst]=revert_bytes(row,prior,state[dst])
    return info


def check_rollback(backups):
    state={}
    active=str(LIVE.resolve()) if LIVE.is_symlink() else ''
    for backup in backups:
        active=reverse_plan(backup,state,active)['before']
        print('Verified rollback',backup.name,'remaining release',active or 'none')


def rollback(backup):
    state={}
    info=reverse_plan(backup,state,str(LIVE.resolve()) if LIVE.is_symlink() else '')
    if not info['before']:
        subprocess.run(['systemctl','disable','--now',*SYSTEM],check=False)
        subprocess.run(['systemctl','stop',*JOBS],check=False)
    for dst,body in state.items():
        if body is None:dst.unlink(missing_ok=True)
        elif digest(dst)!=hashlib.sha256(body).hexdigest():put(dst,body)
    if info['before']:link(Path(info['before']))
    else:LIVE.unlink(missing_ok=True)
    if (backup/'settings.json').exists():shutil.copy2(backup/'settings.json',ROOT/'settings.json')
    run('systemctl','daemon-reload')
    if info['before']:run('systemctl','restart',SYSTEM[0])
    run('nginx','-t')
    run('systemctl','reload','nginx')


def deploy():
    import grp
    group=grp.getgrnam('nginx').gr_gid
    if REL.parent!=ROOT/'releases' or not re.fullmatch('[a-f0-9]{40}',REL.name):
        raise ValueError('Use the GitHub release directory')
    os.chown(ROOT,0,group)
    ROOT.chmod(0o750)
    stamp=datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    backup=ROOT/'backups'/(stamp+'-'+REL.name[:10])
    backup.mkdir(parents=True,mode=0o700)
    before=str(LIVE.resolve()) if LIVE.is_symlink() else ''
    prior={base/k:digest(base/k) for base in PUBLIC for k in ('social-analytics.html','social-analytics.js')}
    targets=stage()
    rows=[]
    for n,(dst,body) in enumerate(targets.items()):
        original=digest(dst)
        if dst in prior and prior[dst]!=original:raise RuntimeError('Concurrent report change')
        if original and not before and dst not in prior:raise RuntimeError('Unmanaged destination '+str(dst))
        if original:shutil.copy2(dst,backup/str(n))
        rows.append(dict(file=str(dst),before=original,after=hashlib.sha256(body).hexdigest()))
    (backup/'manifest.json').write_text(json.dumps(dict(before=before,release=str(REL),files=rows)))
    if (ROOT/'settings.json').exists():shutil.copy2(ROOT/'settings.json',backup/'settings.json')
    print('Rollback: python3 -B',HERE/'deploy.py','rollback',backup,flush=True)
    run('python3','-B','-m','features.yt_landing.pages')
    os.chown(ROOT/'settings.json',0,group)
    (ROOT/'settings.json').chmod(0o640)
    try:
        link(REL)
        for dst,body in targets.items():
            if dst in prior and digest(dst)!=prior[dst]:raise RuntimeError('Concurrent report change')
            if digest(dst)!=hashlib.sha256(body).hexdigest():put(dst,body)
        run('nginx','-t')
        run('systemctl','daemon-reload')
        run('systemctl','start',JOBS[0],JOBS[1])
        run('systemctl','enable',*SYSTEM)
        run('systemctl','restart',SYSTEM[0])
        run('curl','-sSf','--retry-connrefused','--retry','5','http://127.0.0.1:18959/health')
        run('systemctl','start',*SYSTEM[1:])
        run('systemctl','reload','nginx')
        run('systemctl','is-active',*SYSTEM)
        assert all(digest(Path(r['file']))==r['after'] for r in rows)
        print('Deployed',REL.name,len(rows),'files')
    except Exception:
        rollback(backup)
        raise


if __name__=='__main__':
    assert subprocess.check_output(['findmnt','-n','-o','UUID','--target','/mnt/data-disk']).decode().strip()=='3e8ac4e8-7770-456d-9e89-2ec5dd405fa8'
    if sys.argv[1:] == ['apply']:deploy()
    elif len(sys.argv)==3 and sys.argv[1]=='rollback':rollback(Path(sys.argv[2]))
    elif len(sys.argv)>=3 and sys.argv[1]=='check-rollback':check_rollback(map(Path,sys.argv[2:]))
    else:raise SystemExit('apply, rollback BACKUP_DIR or check-rollback BACKUP_DIR ...')
