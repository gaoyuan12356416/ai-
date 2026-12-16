"""Scoped installation and guarded restoration of the extra view on the existing report."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from urllib.request import urlopen

SOURCE = Path(__file__).resolve().parents[1]
SERVICE = Path('/opt/social-material-effects/current')
WEB = Path('/root/drama_material_service')
STATE = Path('/mnt/data-disk/ai-cut-effects')
BASE = '91b0b958b4fe19fe8426aa204fb85da930d68ea2'
API = 'features/x_material_effects/api.py'
UNITS = ['ai-cut-effects-refresh.' + ext for ext in ('service','timer')]
BASEFILES = [API,'static/quick-nav.js','static/x-material-effects.html','static/x-material-effects.js']
NEWFILES = ['features/social_material_effects/ai_report.py','features/social_material_effects/ai_source.py',
            'static/ai-cut-effects.js','static/ai-cut-effects.css']
FILES = {f: (WEB if f.startswith('static/') else SERVICE)/f for f in BASEFILES+NEWFILES}
FILES.update({'deploy/'+u: Path('/etc/systemd/system')/u for u in UNITS})
PUBLIC = ['nginx/'+name for name in ('ai-cut-effects.css','ai-cut-effects.js',
          'x-material-effects.js','x-material-effects.html','quick-nav.js')]
FILES.update({k: Path('/usr/share/nginx/html')/Path(k).name for k in PUBLIC})


def origin(f):
    return 'static/'+Path(f).name if f.startswith('nginx/') else f


def run(*args):
    return subprocess.run(args,check=True,cwd=SOURCE,stdout=subprocess.PIPE).stdout


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else ''


def check():
    if run('git','status','--porcelain') or run('git','rev-parse','HEAD') != run('git','rev-parse','@{u}'):
        raise RuntimeError('use a clean, verified GitHub checkout')
    if run('findmnt','-no','UUID','/mnt/data-disk').strip()!=b'3e8ac4e8-7770-456d-9e89-2ec5dd405fa8':
        raise RuntimeError('data disk')
    for f,p in FILES.items():
        if p.is_symlink() or not (SOURCE/origin(f)).is_file():
            raise RuntimeError(f)
        if origin(f) in BASEFILES:
            if p.read_bytes()!=run('git','show',BASE+':'+origin(f)):
                raise RuntimeError('live baseline changed '+f)
        elif p.exists():
            raise RuntimeError('already exists '+f)
    run('systemd-analyze','verify',*[str(SOURCE/'deploy'/u) for u in UNITS])
    run('systemctl','is-active','social-material-effects-report.service')
    print('Live report and navigation baselines match', flush=True)


def replace(src, dst):
    fd, name = tempfile.mkstemp(dir=dst.parent, prefix='.cut-install-')
    os.close(fd)
    try:
        shutil.copy2(src,name)
        os.chmod(name,0o644)
        os.replace(name,dst)
    finally:
        Path(name).unlink(missing_ok=True)


def activate():
    run('systemctl','restart','social-material-effects-report.service')
    import time
    for _ in range(30):
        try:
            with urlopen('http://127.0.0.1:18989/healthz',timeout=3) as r:
                if json.load(r).get('ok'):
                    return
        except OSError:
            time.sleep(.4)
    raise RuntimeError('report did not become ready')


def rollback(backup):
    log=json.loads((backup/'files.json').read_bytes())
    if log['report']!=str(SERVICE.resolve()):
        raise RuntimeError('report path has changed')
    for f,p in FILES.items():
        record=log['files'][f]
        if digest(p) not in (record['before'],record['after']) or digest(backup/f)!=record['before']:
            raise RuntimeError('preserve concurrent edit: '+f)
    if FILES['deploy/'+UNITS[1]].is_file():
        run('systemctl','disable','--now',UNITS[1])
    if FILES['deploy/'+UNITS[0]].is_file():
        run('systemctl','stop',UNITS[0])
    changed = digest(FILES[API]) != log['files'][API]['before']
    for f,p in FILES.items():
        if origin(f) in BASEFILES and digest(p)!=log['files'][f]['before']:
            replace(backup/f,p)
    if changed:
        activate()
    for f,p in FILES.items():
        if origin(f) not in BASEFILES:
            p.unlink(missing_ok=True)
    run('systemctl','daemon-reload')
    print('Restored report, preserving private snapshot.')


def apply(backup):
    check()
    backup.mkdir(mode=0o700)
    log=dict(report=str(SERVICE.resolve()),files={},commit=run('git','rev-parse','HEAD').decode().strip())
    for f,p in FILES.items():
        if origin(f) in BASEFILES:
            (backup/f).parent.mkdir(parents=True,exist_ok=True)
            shutil.copy2(p,backup/f)
        log['files'][f]=dict(before=digest(backup/f),after=digest(SOURCE/origin(f)))
    (backup/'files.json').write_text(json.dumps(log))
    check()
    STATE.mkdir(exist_ok=True,mode=0o700)
    if STATE.is_symlink() or STATE.stat().st_mode & 0o077:
        raise RuntimeError('unsafe snapshot permissions')
    def install(f):
        p=FILES[f]
        if digest(p)!=log['files'][f]['before']:
            raise RuntimeError('concurrent change '+f)
        replace(SOURCE/origin(f),p)
        if digest(p)!=log['files'][f]['after']:
            raise RuntimeError(f)
    try:
        for f in NEWFILES+['deploy/'+u for u in UNITS]:
            install(f)
        run('systemctl','daemon-reload')
        run('systemctl','start',UNITS[0])
        data=json.loads((STATE/'report.json').read_bytes())
        if not data.get('posts') or data.get('degraded'):
            raise RuntimeError('no complete starting snapshot')
        print('Read-only refresh succeeded',data['created'],len(data['posts']),flush=True)
        install(API)
        activate()
        for f in ['static/x-material-effects.js','static/x-material-effects.html','static/quick-nav.js']:
            install(f)
        for f in PUBLIC:
            install(f)
        run('systemctl','enable','--now',UNITS[1])
        run('systemctl','is-active',UNITS[1])
        print('Activated',log['commit'],str(backup))
    except Exception:
        rollback(backup)
        raise


def publish_static(backup):
    # Complete the Nginx mirror switch when the reporting server is already active.
    log=json.loads((backup/'files.json').read_bytes())
    if run('git','status','--porcelain') or run('git','rev-parse','HEAD')!=run('git','rev-parse','@{u}'):
        raise RuntimeError('verify checkout')
    for f,p in FILES.items():
        if f not in PUBLIC:
            if digest(p)!=log['files'][f]['after'] or digest(SOURCE/f)!=digest(p):
                raise RuntimeError('private mirror changed '+f)
            continue
        record=log['files'][origin(f)]
        if p.is_symlink() or digest(p)!=record['before']:
            raise RuntimeError('public files diverged '+f)
        if record['before']:
            (backup/f).parent.mkdir(exist_ok=True,parents=True)
            shutil.copy2(p,backup/f)
        if digest(backup/f)!=record['before']:
            raise RuntimeError('backup check '+f)
        log['files'][f]=record
    log['static_commit']=run('git','rev-parse','HEAD').decode().strip()
    record_path=backup/'files.json.new'
    record_path.write_text(json.dumps(log))
    os.replace(record_path,backup/'files.json')
    for f in PUBLIC:
        if digest(FILES[f])!=log['files'][f]['before']:
            raise RuntimeError('concurrent public edit '+f)
        replace(SOURCE/origin(f),FILES[f])
        if digest(FILES[f])!=log['files'][f]['after']:
            raise RuntimeError('public verification failed '+f)
    print('Nginx static comparison assets match private mirror',len(PUBLIC))


if __name__=='__main__':
    os.umask(0o077)
    action=sys.argv[1]
    if action=='check':
        check()
    elif action=='publish-static':
        publish_static(Path(sys.argv[2]).resolve())
    elif action in ('apply','rollback'):
        {'apply':apply,'rollback':rollback}[action](Path(sys.argv[2]).resolve())
    else:
        raise ValueError('check | apply DIR | rollback DIR')
