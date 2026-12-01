"""Overlay this published patch; restart only the graceful X Tag template owner."""
import argparse
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import time
from urllib.request import urlopen

SOURCE = Path(__file__).resolve().parents[2]
ROOT = SOURCE.parent
LINK = Path('/opt/x-tag-publisher/current')
RELEASE = ROOT / 'release'
MANIFEST = ROOT / 'manifest.json'
BASE = '39f713ea0bd7b4e717a509c211c5769a2d994e16'
ADAPTER = 'features/x_tag_publish/candidate_pool.py'
SERVICE = 'features/x_auto_posts/service.py'
STATIC = ('x-tag-auto-publish-runs.js', 'x-tag-auto-publish-runs.html')
UNIT = 'x-tag-auto.service'
HEALTH = '/opt/publish-scheduler-health/current/scripts/publish_scheduler_health.py'


def call(*args):
    return subprocess.check_output(list(map(str, args)), text=True).strip()


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def install(source, target):
    temp = target.with_name('.' + target.name + '.partial-' + str(os.getpid()))
    shutil.copy2(source, temp)
    if target.exists():
        stat = target.stat()
        os.chown(temp, stat.st_uid, stat.st_gid)
    os.replace(temp, target)


def scheduler(action, name):
    args = ['python3', HEALTH, action, '--lane', 'x', '--output', str(ROOT / name)]
    if action == 'restore':
        args += ['--baseline', str(ROOT / 'schedulers-before.json'), '--wait-seconds', '25']
    result = subprocess.run(args, capture_output=True, text=True)
    if result.returncode:
        print('Scheduler report needs inspection:', ROOT / name, flush=True)
    if not (ROOT / name).exists():
        raise RuntimeError('Scheduler snapshot unavailable')


def stage():
    if MANIFEST.exists() or RELEASE.exists():
        raise RuntimeError('Already staged')
    if call('git', '-C', SOURCE, 'status', '--porcelain'):
        raise RuntimeError('Source must be clean')
    commit = call('git', '-C', SOURCE, 'rev-parse', 'HEAD')
    if not call('git', '-C', SOURCE, 'branch', '-r', '--contains', commit):
        raise RuntimeError('Commit is not verified on origin')
    old = LINK.resolve(strict=True)
    if sha(old / ADAPTER) != '51b007113a3b6e4af4f418b5fdc5590d47f58ed85d78912cf2fbec877ab3b69c':
        raise RuntimeError('Candidate adapter changed; reconcile first')
    scheduler('snapshot', 'schedulers-before.json')
    call('cp', '-a', old, RELEASE)
    install(SOURCE / ADAPTER, RELEASE / ADAPTER)
    patch = subprocess.check_output(['git', '-C', str(SOURCE), 'diff', BASE, commit, '--', SERVICE])
    for args in (['--check', '-'], ['-']):
        subprocess.run(['git', 'apply', *args], input=patch, cwd=RELEASE, check=True)
    for name in ('test_x_tag_candidate_partial.py', 'test_x_tag_submissions.py'):
        install(SOURCE / 'scripts' / name, RELEASE / 'scripts' / name)
    backup = ROOT / 'backup'
    backup.mkdir(mode=0o700)
    files = {}
    for name in STATIC:
        relative = 'static/' + name
        install(SOURCE / relative, RELEASE / relative)
        baseline = subprocess.check_output(['git', '-C', str(SOURCE), 'show', BASE + ':' + relative])
        for web in (Path('/usr/share/nginx/html'), Path('/root/drama_material_service/static')):
            target = (web / name).resolve(strict=True)
            if str(target) in files:
                continue
            if target.read_bytes() != baseline:
                raise RuntimeError('Static baseline changed: ' + str(target))
            saved = backup / str(len(files))
            shutil.copy2(target, saved)
            files[str(target)] = dict(source=relative, backup=str(saved), before=sha(target), after=sha(SOURCE / relative))
    dbpath = Path('/mnt/data-disk/x-tag-publisher/auto/x-auto-post.sqlite3')
    with closing(sqlite3.connect(dbpath.as_uri() + '?mode=ro', uri=True)) as db:
        with closing(sqlite3.connect(str(backup / 'auto.sqlite3'))) as copy:
            db.backup(copy, pages=1000, sleep=.01)
    info = dict(commit=commit, previous=str(old), files=files,
                code_before={p: sha(old / p) for p in (ADAPTER, SERVICE)},
                code_after={p: sha(RELEASE / p) for p in (ADAPTER, SERVICE)})
    MANIFEST.write_text(json.dumps(info, indent=2))
    print(json.dumps(dict(status='staged', commit=commit, release=str(RELEASE))), flush=True)


def healthy():
    for _ in range(60):
        try:
            with urlopen('http://127.0.0.1:18843/health', timeout=2) as response:
                if json.load(response).get('ok'):
                    return
        except OSError:
            pass
        time.sleep(.5)
    raise RuntimeError('X Tag template service not ready')


def link(path):
    temporary = LINK.with_name('.partial-' + str(os.getpid()))
    temporary.symlink_to(path)
    os.replace(temporary, LINK)


def activate(rollback=False):
    info = json.loads(MANIFEST.read_text())
    previous = Path(info['previous'])
    before, after = (RELEASE, previous) if rollback else (previous, RELEASE)
    if LINK.resolve() != before:
        raise RuntimeError('Active release changed')
    for side, root in (('before', previous), ('after', RELEASE)):
        if any(sha(root / name) != digest for name, digest in info['code_' + side].items()):
            raise RuntimeError('Release source changed')
    for target, row in info['files'].items():
        if sha(target) != row['after' if rollback else 'before']:
            raise RuntimeError('Static source changed: ' + target)
    link(after)
    try:
        # SIGTERM closes admission; non-daemon request threads finish normally.
        # The unit has TimeoutStopSec=infinity and SendSIGKILL=no.
        call('systemctl', 'restart', UNIT)
        healthy()
        for target, row in info['files'].items():
            install(Path(row['backup']) if rollback else SOURCE / row['source'], Path(target))
    except BaseException:
        link(before)
        call('systemctl', 'restart', UNIT)
        healthy()
        for target, row in info['files'].items():
            install(SOURCE / row['source'] if rollback else Path(row['backup']), Path(target))
        raise
    finally:
        scheduler('restore', 'schedulers-rollback.json' if rollback else 'schedulers-after.json')
    print(json.dumps(dict(status='rolled_back' if rollback else 'active',
        commit=info['commit'], release=str(after), restarted=UNIT, ledger_restored=False)), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('mode', choices=['stage', 'activate', 'rollback'])
    args = parser.parse_args()
    if call('findmnt', '-nro', 'UUID', '/mnt/data-disk') != '3e8ac4e8-7770-456d-9e89-2ec5dd405fa8':
        raise RuntimeError('Required data disk unavailable')
    if args.mode == 'stage':
        stage()
    else:
        activate(args.mode == 'rollback')
