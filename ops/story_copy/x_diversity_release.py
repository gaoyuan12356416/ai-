"""GitHub-first, code-only switch of the independent caption worker."""
import argparse
from contextlib import closing
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import time

LINK = Path('/opt/story-copy/current')
DB = Path('/mnt/data-disk/story-copy/captions.sqlite3')
WORKER = 'story-copy-worker.service'
BASE = 'ee078b87f0d3bb744071e0558c4c7a068a407d9c'
FILES = ['features/story_copy/' + n + '.py' for n in ('generator', 'store', 'worker')]
PROTECTED = ('x-post-automation.service', 'x-tag-publisher.service', 'x-tag-auto.service',
             'fb-auto-post-service.service', 'tt-promotion.service', 'tt-auto-post-service.service',
             'pipeline-coordinator.service', 'story-copy-settings.service')


def run(*args):
    return subprocess.check_output([str(a) for a in args], text=True).strip()


def state(unit, field):
    return run('systemctl', 'show', unit, '-p', field, '--value')


def connect(readonly=False):
    return sqlite3.connect(DB.as_uri() + '?mode=ro' if readonly else str(DB), uri=readonly, timeout=3)


def save(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n')


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def stage(args):
    root = args.root
    root.mkdir(exist_ok=False)
    (root / 'backup').mkdir(mode=0o700)
    old = LINK.resolve(strict=True)
    new = root / 'runtime'
    shutil.copytree(old, new, symlinks=True, ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
    hashes = {}
    for rel in FILES:
        existed = bool(run('git', '-C', args.repo, 'ls-tree', '--name-only', BASE, '--', rel))
        before = subprocess.check_output(['git', '-C', str(args.repo), 'show', BASE + ':' + rel]) if existed else None
        if (old / rel).is_symlink() or ((old / rel).read_bytes() if (old / rel).exists() else None) != before:
            raise RuntimeError('Live source differs from reviewed baseline: ' + rel)
        if (new / rel).is_symlink():
            raise RuntimeError('Changed source is symlinked: ' + rel)
        (new / rel).write_bytes(subprocess.check_output(['git', '-C', str(args.repo), 'show', args.revision + ':' + rel]))
        hashes[rel] = dict(before=digest(old / rel) if existed else None, after=digest(new / rel))
    with closing(connect(True)) as source, closing(sqlite3.connect(root / 'backup/captions.sqlite3')) as target:
        source.backup(target, pages=2048, sleep=.1)
        if target.execute('PRAGMA quick_check').fetchone()[0] != 'ok':
            raise RuntimeError('Caption backup integrity check failed')
    os.chmod(root / 'backup/captions.sqlite3', 0o600)
    (root / 'backup/worker.service').write_text(run('systemctl', 'cat', WORKER) + '\n')
    save(root / 'manifest.json', dict(before=str(old), after=str(new), revision=args.revision,
                                    base=BASE, files=hashes))
    shutil.copy2(__file__, root / 'release.py')
    print(json.dumps(dict(staged=str(root), revision=args.revision)), flush=True)


def check_sources(manifest):
    for rel, hashes in manifest['files'].items():
        for which in ('before', 'after'):
            path = Path(manifest[which]) / rel
            if (digest(path) if path.exists() else None) != hashes[which] or path.is_symlink():
                raise RuntimeError('Recorded source changed: ' + rel)


def wait_idle():
    last_report = 0
    while True:
        with closing(connect()) as db:
            db.execute('BEGIN IMMEDIATE')
            ids = [r[0] for r in db.execute('SELECT id FROM batches WHERE finished IS NULL')]
            if not ids and not db.execute("SELECT 1 FROM jobs WHERE state='generating' LIMIT 1").fetchone():
                # Excludes claims until the idle worker has stopped. Never kill a generation.
                run('systemctl', 'stop', WORKER)
                db.rollback()
                return
            db.rollback()
        if time.monotonic() - last_report > 10:
            print('Waiting for existing caption batches', ids, flush=True)
            last_report = time.monotonic()
        time.sleep(.5)


def verify(root, manifest, which):
    check_sources(manifest)
    if LINK.resolve() != Path(manifest[which]):
        raise RuntimeError('Active release link mismatch')
    pid = int(state(WORKER, 'MainPID'))
    if not pid or Path('/proc', str(pid), 'cwd').resolve() != Path(manifest[which]):
        raise RuntimeError('Caption worker does not run the selected release')
    with closing(connect(True)) as db:
        db.execute('PRAGMA query_only=ON')
        db.execute('ATTACH DATABASE ? AS old', ((root / 'backup/captions.sqlite3').as_uri() + '?mode=ro',))
        counts = dict(
            missing_jobs=db.execute('SELECT count(*) FROM old.jobs o LEFT JOIN jobs n ON n.key=o.key WHERE n.key IS NULL').fetchone()[0],
            changed_finals=db.execute('SELECT count(*) FROM old.jobs o JOIN jobs n ON n.key=o.key WHERE o.final IS NOT NULL AND o.final IS NOT n.final').fetchone()[0],
            changed_drafts=db.execute('SELECT count(*) FROM old.jobs o JOIN jobs n ON n.key=o.key WHERE o.draft IS NOT NULL AND o.draft IS NOT n.draft').fetchone()[0],
        )
    if any(counts.values()):
        raise RuntimeError('Frozen caption records changed: ' + json.dumps(counts))
    return dict(checked_at=time.time(), worker_pid=pid, release=str(LINK.resolve()), ledger=counts)


def switch(args):
    manifest = json.loads((args.root / 'manifest.json').read_text())
    before, after = ('after', 'before') if args.mode == 'rollback' else ('before', 'after')
    check_sources(manifest)
    if LINK.resolve() != Path(manifest[before]):
        raise RuntimeError('Concurrent release detected')
    was_active = state(WORKER, 'ActiveState') == 'active'
    if not was_active:
        raise RuntimeError('Caption worker is not active; inspect before switching')
    protected = {u: state(u, 'MainPID') for u in PROTECTED}
    save(args.root / (args.mode + '-start.json'), dict(at=time.time(), protected_pids=protected))
    try:
        wait_idle()
        if LINK.resolve() != Path(manifest[before]):
            raise RuntimeError('Concurrent release detected after drain')
        temp = LINK.with_name('.x-diversity-' + str(os.getpid()))
        temp.symlink_to(manifest[after], target_is_directory=True)
        os.replace(temp, LINK)
    finally:
        if was_active and state(WORKER, 'ActiveState') != 'active':
            run('systemctl', 'start', WORKER)
    # systemd start can return just before Python enters the working directory.
    result = verify(args.root, manifest, after)
    result['protected_pids'] = {u: state(u, 'MainPID') for u in PROTECTED}
    if result['protected_pids'] != protected:
        raise RuntimeError('Unrelated service PID changed; inspect before acceptance')
    save(args.root / (args.mode + '.json'), result)
    print(json.dumps(result), flush=True)


def main():
    p = argparse.ArgumentParser()
    p.add_argument('mode', choices=('stage', 'activate', 'rollback', 'verify'))
    p.add_argument('--root', required=True, type=Path)
    p.add_argument('--repo', type=Path)
    p.add_argument('--revision')
    args = p.parse_args()
    args.root = args.root.resolve()
    if not args.root.is_relative_to(Path('/mnt/data-disk')):
        raise RuntimeError('Deployment belongs on the data disk')
    if run('findmnt', '-nro', 'UUID', '/mnt/data-disk') != '3e8ac4e8-7770-456d-9e89-2ec5dd405fa8':
        raise RuntimeError('Data disk is unavailable')
    args.root.parent.mkdir(parents=True, exist_ok=True)
    with (args.root.parent / 'deploy.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if args.mode == 'stage':
            stage(args)
        elif args.mode == 'verify':
            print(json.dumps(verify(args.root, json.loads((args.root / 'manifest.json').read_text()), 'after')))
        else:
            switch(args)


if __name__ == '__main__':
    main()
