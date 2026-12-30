"""Stage material product metadata, then activate the grouped GET-only report."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
BASE = '67f44bce81092da5918e875eeb064aede5f0c879'
BACKUP = ROOT.parent / 'backup'
REPORT = Path('/opt/social-material-effects/current/features/social_material_effects')
PATHS = {'report': REPORT, 'main': Path('/root/drama_material_service/static'),
         'web': Path('/usr/share/nginx/html')}
MODULES = ('ai_source.py','ai_report.py')
ASSETS = ('ai-cut-effects.css','ai-cut-effects.js','x-material-effects.html')
NEW = ()
SERVICE = 'social-material-effects-report.service'


def require(ok, what):
    if not ok:
        raise RuntimeError(str(what))


def git(*args):
    return subprocess.check_output(['git', *args], cwd=ROOT)


def source(name):
    return ('features/social_material_effects/' if name in MODULES else 'static/') + name


def digest(buf):
    return hashlib.sha256(buf).hexdigest() if buf is not None else None


def current(path):
    require(not path.is_symlink(), path)
    return digest(path.read_bytes()) if path.is_file() else None


def plan():
    html = git('show','HEAD:static/x-material-effects.html')
    for lane, folder in PATHS.items():
        for name in MODULES if lane=='report' else ASSETS:
            key = source(name)
            after = digest(git('show','HEAD:'+key))
            before = None if name in NEW else digest(git('show',BASE+':'+key))
            require(current(folder/name)==before, 'Live file changed: '+str(folder/name))
            require(current(ROOT/key)==after, 'Checkout changed: '+name)
            if name in ASSETS[:-1]:
                require(('/'+name+'?v='+after[:12]+'"').encode() in html, 'Cache URL: '+name)
            yield dict(lane=lane,name=name,before=before,after=after)


def switch(row, rollback=False):
    lane, name = row['lane'], row['name']
    path = PATHS[lane]/name
    start, end = (row['after'],row['before']) if rollback else (row['before'],row['after'])
    if current(path)==end:
        return False
    require(current(path)==start, 'Preserve concurrent change: '+str(path))
    if end is None:
        path.unlink()
    else:
        src = BACKUP/lane/name if rollback else ROOT/source(name)
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix='.ai-cut-')
        os.close(fd)
        try:
            shutil.copyfile(src,tmp)
            os.chmod(tmp, (src.stat().st_mode & 0o777) if rollback else 0o644)
            require(current(Path(tmp))==end and current(path)==start, path)
            os.replace(tmp,path)
        finally:
            Path(tmp).unlink(missing_ok=True)
    require(current(path)==end, path)
    return True


def restart():
    subprocess.run(['systemctl','restart',SERVICE],check=True)
    for _ in range(50):
        try:
            with urlopen('http://127.0.0.1:18989/healthz',timeout=2) as res:
                if json.load(res).get('ok'):
                    return
        except OSError:
            time.sleep(.25)
    raise RuntimeError('Read-only report unavailable')


def restore(rows):
    changed = False
    conflicts = []
    for r in reversed(rows):
        try:
            if switch(r,True) and r['name']=='ai_report.py':
                changed = True
        except RuntimeError as err:
            conflicts.append(str(err))
    if changed:
        restart()
    require(not conflicts,conflicts)


def run(action):
    commit = git('rev-parse','HEAD').decode().strip()
    record = BACKUP/'manifest.json'
    if action in ('check','stage'):
        rows = list(plan())
        if action=='stage':
            BACKUP.mkdir(mode=0o700)
            for r in rows:
                if r['before'] is None:
                    continue
                copy=BACKUP/r['lane']/r['name']
                copy.parent.mkdir(exist_ok=True)
                shutil.copy2(PATHS[r['lane']]/r['name'],copy)
                require(current(copy)==r['before'],copy)
            record.write_text(json.dumps(dict(commit=commit, report=str(REPORT.resolve()), files=rows),indent=2))
            switch(rows[0])  # The next snapshot includes material products on verified posts.
    else:
        meta=json.loads(record.read_text())
        require(meta['commit']==commit and meta['report']==str(REPORT.resolve()),'Check release paths')
        rows=meta['files']
        if action=='rollback':
            restore(rows)
        if action=='activate':
            snapshot=json.loads(Path('/mnt/data-disk/ai-cut-effects/report.json').read_bytes())
            require(snapshot.get('control_scope')=='recommended_drama_hit' and
                    all('product' in p for p in snapshot['posts']), 'Await updated snapshot')
            try:
                require(current(REPORT/'ai_source.py')==rows[0]['after'],'Collector changed')
                for row in rows[1:]:
                    installed = switch(row)
                    if installed and row['name']=='ai_report.py':
                        restart()
            except Exception:
                restore(rows)
                raise
        for r in rows:
            path=PATHS[r['lane']]/r['name']
            require(current(path)==r['before' if action=='rollback' else 'after'],path)
            if r['before']:
                require(current(BACKUP/r['lane']/r['name'])==r['before'],'Backup '+r['name'])
    print(action,commit,len(rows),'files',BACKUP)


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('action',choices=['check','stage','activate','verify','rollback'])
    args=parser.parse_args()
    uuid=subprocess.check_output(['findmnt','-nro','UUID','/mnt/data-disk']).strip()
    require(uuid==b'3e8ac4e8-7770-456d-9e89-2ec5dd405fa8' and ROOT.is_relative_to('/mnt/data-disk'),
            'Missing release disk')
    run(args.action)
