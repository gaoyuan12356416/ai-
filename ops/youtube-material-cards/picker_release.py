"""Stage a scoped release under <deployment>/source, then apply or roll back."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
from urllib.error import HTTPError
from urllib.request import urlopen


SOURCE = Path(__file__).resolve().parents[2]
ROOT = SOURCE.parent
BACKUP = ROOT / 'backup'
RELEASE = ROOT / 'release'
CURRENT = Path('/opt/youtube-material-cards/current')
UNIT = 'youtube-material-cards.service'
MODULE = Path('features/youtube_auto_publish')
STATIC = (Path('/root/drama_material_service/static'), Path('/usr/share/nginx/html'))
ASSETS = ('youtube-channel-pool.css', 'youtube-channel-pool.js', 'youtube-channels.html')
BASE = {
    'source.py': '6825f469f9ffb3944757d866250dac65539c0fa5d2c9b253e7d49adab120e57e',
    'material_cards.py': 'b16c5208905ad53f384cd629b449020b6428c0767109583db1e6acb4c5b30787',
    'youtube-channel-pool.css': '20413309df677137f08094dab7432310e6e0186a4542cbd6284b52be29da1378',
    'youtube-channel-pool.js': 'b67ba110c1fa7d3ce4c9647578b27291482b908c1866e241771e822319623d50',
    'youtube-channels.html': '9536f4e436dfc9cae2074f3a701878a7ed447df6ec19294f85b3481f470ae64e',
}


def run(*args):
    return subprocess.check_output(args, text=True).strip()


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def require(path, expected):
    if sha(path) != expected:
        raise RuntimeError('Version changed: ' + str(path))


def pids():
    return {name:run('systemctl','show',name,'-p','MainPID','--value') for name in
            (UNIT,'drama-material-api.service','youtube-auto-publish-worker.service','nginx.service')}


def prepare():
    previous = CURRENT.resolve(strict=True)
    for name in ('source.py', 'material_cards.py'):
        require(previous / MODULE / name, BASE[name])
    for directory in STATIC:
        for name in ASSETS:
            require(directory / name, BASE[name])
    shutil.copytree(previous, RELEASE, symlinks=True, ignore=shutil.ignore_patterns('__pycache__'))
    for name in ('card_filter.py', 'material_cards.py', 'source.py'):
        shutil.copy2(SOURCE / MODULE / name, RELEASE / MODULE / name)
    run('python3','-m','compileall','-q',str(RELEASE / MODULE))
    run('node','--check',str(SOURCE / 'static' / ASSETS[1]))
    for ix, directory in enumerate(STATIC):
        store = BACKUP / str(ix)
        store.mkdir(parents=True)
        for name in ASSETS:
            shutil.copy2(directory / name, store / name)
            require(store / name, BASE[name])
    manifest = dict(commit=(ROOT / 'commit').read_text().strip(), previous=str(previous),
                    assets={n:sha(SOURCE/'static'/n) for n in ASSETS}, before=pids())
    (BACKUP/'manifest.json').write_text(json.dumps(manifest, indent=2))
    print(json.dumps(manifest))


def switch(target):
    link = CURRENT.with_name('picker-' + ROOT.name)
    link.symlink_to(target, target_is_directory=True)
    os.replace(link, CURRENT)
    run('systemctl', 'restart', UNIT)
    for _ in range(30):
        try:
            with urlopen('http://127.0.0.1:8851/api/youtube-auto-publish/material-cards?picker=1',timeout=6):
                raise RuntimeError('Unauthenticated request accepted')
        except HTTPError as error:
            error.close()
            if error.code == 401:
                return
            raise
        except OSError:
            time.sleep(.3)
    raise RuntimeError('Material cards service did not start')


def apply(rollback):
    manifest = json.loads((BACKUP/'manifest.json').read_text())
    old = Path(manifest['previous'])
    expected, target = (RELEASE,old) if rollback else (old,RELEASE)
    if CURRENT.resolve() != expected:
        raise RuntimeError('Card service release changed')
    for ix, directory in enumerate(STATIC):
        for name in ASSETS:
            require(directory/name, manifest['assets'][name] if rollback else BASE[name])
            require(BACKUP/str(ix)/name, BASE[name])
    if not rollback:
        for name in ('card_filter.py','material_cards.py','source.py'):
            require(RELEASE/MODULE/name, sha(SOURCE/MODULE/name))
    installed = []
    try:
        switch(target)
        for name in ASSETS:
            for ix, directory in enumerate(STATIC):
                live = directory/name
                backup = BACKUP/str(ix)/name
                new = SOURCE/'static'/name
                require(live, manifest['assets'][name] if rollback else BASE[name])
                temp = live.with_suffix(live.suffix+'.picker-new')
                shutil.copy2(backup if rollback else new, temp)
                temp.replace(live)
                installed.append((live, new if rollback else backup))
                require(live, BASE[name] if rollback else manifest['assets'][name])
        run('systemctl','is-active',UNIT)
    except Exception:
        for live, original in reversed(installed):
            shutil.copy2(original,live)
        if CURRENT.resolve() == target:
            switch(expected)
        raise
    result = dict(release=str(CURRENT.resolve()), pids=pids(), rollback=rollback)
    (ROOT/('rollback.json' if rollback else 'active.json')).write_text(json.dumps(result,indent=2))
    print(json.dumps(result))


if __name__ == '__main__':
    action, = sys.argv[1:]
    if action == 'prepare':
        prepare()
    elif action in ('apply','rollback'):
        apply(action == 'rollback')
    else:
        raise SystemExit('prepare | apply | rollback')
