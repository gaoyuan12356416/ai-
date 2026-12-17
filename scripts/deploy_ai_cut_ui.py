"""Static-only release for the AI material report. Run in a fresh checkout next to backup/."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
BACKUP = ROOT.parent / 'backup'
BASE = '0208b98acce772dbcb2b884330a55191c01f7805'
DEST = {'main': Path('/root/drama_material_service/static'), 'web': Path('/usr/share/nginx/html')}
ASSETS = ('ai-cut-effects.css', 'ai-cut-effects.js', 'x-material-effects.html')
# These pages have separate release histories. Patch only their cached navigation URL.
# The signed-in root redirects to the workbench, which loads its own navigation.
ENTRIES = ('index.html', 'pipeline-monitor.html', 'social-analytics.html', 'moboreels-report.html')
OLD_NAV = b'src="/quick-nav.js?v=eeb5b2123358"'


def git(*args):
    return subprocess.check_output(['git', *args], cwd=ROOT)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def require(ok, message):
    if not ok:
        raise RuntimeError(str(message))


def plan():
    nav = git('show', 'HEAD:static/quick-nav.js')
    tag = b'src="/quick-nav.js?v=' + sha(nav)[:12].encode() + b'"'
    files = {f: git('show', 'HEAD:static/'+f) for f in ASSETS}
    page = files[ASSETS[-1]]
    require(tag in page, 'Unexpected navigation URL')
    for name in ASSETS[:2]:
        require(('/'+name+'?v='+sha(files[name])[:12]+'"').encode() in page, name)
    for lane, directory in DEST.items():
        require((directory/'quick-nav.js').read_bytes() == nav, 'Check current navigation version')
        for name in ASSETS + ENTRIES:
            path = directory / name
            require(path.is_file() and not path.is_symlink(), path)
            old = path.read_bytes()
            if name in ASSETS:
                if old == files[name]:
                    continue
                require(old == git('show', BASE+':static/'+name), 'Report changed: '+str(path))
                new = files[name]
            elif tag in old:
                continue
            elif old.count(OLD_NAV) == 1:
                new = old.replace(OLD_NAV, tag)
            else:
                print('Keeping independent navigation version', path)
                continue
            yield dict(lane=lane, name=name, before=sha(old), after=sha(new)), new


def swap(row, data, reverse=False):
    path = DEST[row['lane']] / row['name']
    before, after = (row['after'], row['before']) if reverse else (row['before'], row['after'])
    require(sha(data) == after and not path.is_symlink(), path)
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix='.cut-ui-', delete=False) as f:
        tmp = Path(f.name)
        f.write(data)
    try:
        shutil.copymode(path, tmp)
        require(sha(path.read_bytes()) == before, 'Concurrent change: '+str(path))
        os.replace(tmp, path)
        require(sha(path.read_bytes()) == after, path)
    finally:
        tmp.unlink(missing_ok=True)


def restore(rows):
    conflicts = []
    for row in reversed(rows):
        lane, name = row['lane'], row['name']
        path = DEST[lane]/name
        current = sha(path.read_bytes())
        if current == row['after']:
            swap(row, (BACKUP/lane/name).read_bytes(), reverse=True)
        elif current != row['before']:
            conflicts.append(str(path))
    require(not conflicts, 'Preserved concurrent changes: '+str(conflicts))


def run(action):
    commit = git('rev-parse', 'HEAD').decode().strip()
    manifest = BACKUP/'manifest.json'
    if action in ('rollback', 'verify'):
        record = json.loads(manifest.read_text())
        require(record['commit'] == commit, 'Wrong release directory')
        rows = record['files']
        if action == 'rollback':
            restore(rows)
        for row in rows:
            lane, name = row['lane'], row['name']
            require(sha((BACKUP/lane/name).read_bytes()) == row['before'], 'Backup mismatch: '+name)
            target = row['before'] if action == 'rollback' else row['after']
            require(sha((DEST[lane]/name).read_bytes()) == target, name)
    else:
        changes = list(plan())
        rows = [r for r, data in changes]
        if action == 'apply':
            BACKUP.mkdir(mode=0o700)
            for row in rows:
                lane, name = row['lane'], row['name']
                copy = BACKUP/lane/name
                copy.parent.mkdir(exist_ok=True)
                shutil.copy2(DEST[lane]/name, copy)
                require(sha(copy.read_bytes()) == row['before'], name)
            manifest.write_text(json.dumps(dict(commit=commit, files=rows), indent=2))
            try:
                for row, data in changes:
                    swap(row, data)
            except Exception:
                restore(rows)
                raise
    print(action, commit, len(rows), 'static files', BACKUP)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=['check', 'apply', 'rollback', 'verify'])
    args = parser.parse_args()
    if args.action in ('apply', 'rollback'):
        uuid = subprocess.check_output(['findmnt', '-nro', 'UUID', '/mnt/data-disk']).strip()
        require(uuid == b'3e8ac4e8-7770-456d-9e89-2ec5dd405fa8' and
                ROOT.is_relative_to('/mnt/data-disk'), 'Missing release disk')
    run(args.action)
