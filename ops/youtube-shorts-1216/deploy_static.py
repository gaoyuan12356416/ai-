"""Release only the YouTube Shorts frontend from a dedicated CPU Git checkout.

Usage: python3 -B ops/youtube-shorts-1216/deploy_static.py check|apply|verify|rollback FULL_COMMIT
Use a separate source directory per release. Keep its sibling backup for rollback.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[2]
DISK = Path('/mnt/data-disk')
UUID = '3e8ac4e8-7770-456d-9e89-2ec5dd405fa8'
ORIGIN = 'git@github.com:gaoyuan12356416/ai-.git'
BASE = '73a1d474bcd905163b9a6ddc5579f1a25499ed2b'
NAMES = ('youtube-shorts.css', 'youtube-shorts.js', 'youtube-shorts.html')
DIRS = (Path('/root/drama_material_service/static'), Path('/usr/share/nginx/html'))
BACKUP = ROOT.parent / 'backup'
MANIFEST = BACKUP / 'manifest.json'


def require(ok, reason):
    if not ok:
        raise RuntimeError(reason)


def git(*args):
    return subprocess.check_output(['git', '-C', str(ROOT), *args])


def digest(data):
    return hashlib.sha256(data).hexdigest()


def read(path):
    require(path.is_file() and not path.is_symlink(), 'Missing file or symlink: ' + str(path))
    return path.read_bytes()


def prepare(action, commit):
    require(re.fullmatch('[0-9a-f]{40}', commit), 'Supply the full Git commit')
    require(git('rev-parse', 'HEAD').decode().strip() == commit, 'Checkout mismatch')
    if action in ('check', 'apply'):
        require(git('remote', 'get-url', 'origin').decode().strip() == ORIGIN, 'Unexpected origin')
        require(git('rev-parse', 'FETCH_HEAD').decode().strip() == commit, 'Fetch the release first')
    tool = Path(__file__).resolve()
    require(read(tool) == git('show', commit + ':' + tool.relative_to(ROOT).as_posix()), 'Installer mismatch')
    before, after = {}, {}
    for name in NAMES:
        before[name] = git('show', BASE + ':static/' + name)
        after[name] = git('show', commit + ':static/' + name)
        require(read(ROOT / 'static' / name) == after[name], 'Staging drift: ' + name)
    if action in ('check', 'apply'):
        subprocess.run(['node', '--check', str(ROOT / 'static/youtube-shorts.js')], check=True)
        for name in NAMES[:2]:
            if before[name] != after[name]:
                ref = r'/' + re.escape(name) + r'\?v=[\w.-]+'
                urls = re.findall(ref, after[NAMES[-1]].decode())
                require(len(urls) == 1 and urls[0] not in before[NAMES[-1]].decode(),
                        'Bump the HTML cache version for ' + name)
    return before, after


def install(path, expected, data):
    current = read(path)
    if current == data:
        return
    require(current == expected, 'Concurrent edit: ' + str(path))
    mode = path.stat()
    f = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    tmp = Path(f.name)
    try:
        with f:
            f.write(data)
            f.flush()
            os.fchown(f.fileno(), mode.st_uid, mode.st_gid)
            os.fchmod(f.fileno(), mode.st_mode & 0o777)
            os.fsync(f.fileno())
        require(read(path) == expected, 'Concurrent edit: ' + str(path))
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)
    require(read(path) == data, 'Write mismatch: ' + str(path))


def deploy(action, commit):
    before, after = prepare(action, commit)
    pairs = [(folder / name, BACKUP / (str(i) + '-' + name))
             for name in NAMES for i, folder in enumerate(DIRS)]
    record = {'commit': commit, 'base': BASE, 'files': [
        {'path': str(p), 'backup': b.name, 'before': digest(before[p.name]), 'after': digest(after[p.name])}
        for p, b in pairs]}
    if action in ('check', 'apply'):
        require(not BACKUP.exists(), 'Use a fresh release directory')
        for path, _ in pairs:
            require(read(path) == before[path.name], 'Reconcile live changes: ' + str(path))
        if action == 'apply':
            BACKUP.mkdir(mode=0o700)
            for path, backup in pairs:
                shutil.copy2(path, backup)
                require(read(backup) == before[path.name], 'Backup mismatch: ' + str(path))
            MANIFEST.write_text(json.dumps(record, indent=2) + '\n')
    else:
        require(json.loads(read(MANIFEST)) == record, 'Use the original release and backup')
        for path, backup in pairs:
            require(read(backup) == before[path.name], 'Backup drift: ' + str(backup))
            require(read(path) in (before[path.name], after[path.name]), 'Later changes: ' + str(path))
    if action in ('apply', 'rollback'):
        # Assets first, then the two HTML entrypoints. Rollback can resume a partial switch.
        for path, backup in pairs:
            if action == 'apply':
                install(path, before[path.name], after[path.name])
            else:
                install(path, after[path.name], read(backup))
    desired = before if action in ('check', 'rollback') else after
    for path, _ in pairs:
        require(read(path) == desired[path.name], 'Verification mismatch: ' + str(path))
    print(action, 'ok', commit, len(pairs), 'static files', 'backup', BACKUP)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('check', 'apply', 'verify', 'rollback'))
    parser.add_argument('commit')
    args = parser.parse_args()
    require(ROOT.is_relative_to(DISK) and subprocess.check_output(
        ['findmnt', '-n', '-o', 'UUID', str(DISK)], text=True).strip() == UUID, 'Wrong staging disk')
    deploy(args.action, args.commit)
