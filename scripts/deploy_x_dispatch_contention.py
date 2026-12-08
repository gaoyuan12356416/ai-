"""Overlay the verified coordinator core through its installed safe restart."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import py_compile
import shutil
import sqlite3
import subprocess

CURRENT = Path('/opt/pipeline-dispatch/current')
CORE = 'features/pipeline_dispatch/core.py'
BASE_HASH = '110e710b6702264ed5a3c523da0ad5390862bffe9f42a03d3aa383a9db5c8ebd'
COMPACT_HASH = '7f3e18603663c0f8a61cda92ed7faa958f3ce4ddbc1c4694b800ad57d165090e'
MEDIA = 'features/pipeline_dispatch/media_decision.py'
MEDIA_BASE = 'de59e4b37afd4c55c590b06136b17242b11ead7e4448e61d0da8cf6432b16144'
UNIT = 'pipeline-coordinator.service'
HEALTH = '/opt/publish-scheduler-health/current/scripts/publish_scheduler_health.py'
PROTECTED = ('x-tag-auto.service', 'x-tag-post.service', 'x-post-automation.service', 'drama-material-api.service')


def run(*args): return subprocess.check_output(args, text=True).strip()
def sha(path): return hashlib.sha256(Path(path).read_bytes()).hexdigest()
def pid(unit): return run('systemctl', 'show', unit, '-p', 'MainPID', '--value')


def switch(path):
    temporary = CURRENT.with_name('contention-next')
    temporary.symlink_to(path)
    os.replace(temporary, CURRENT)


def main():
    p = argparse.ArgumentParser()
    p.add_argument('action', choices=('prepare', 'activate', 'verify', 'rollback'))
    p.add_argument('--directory', type=Path, required=True)
    p.add_argument('--sha')
    p.add_argument('--media-selection', action='store_true')
    args = p.parse_args()
    directory = args.directory.resolve()
    directory.relative_to('/mnt/data-disk/x-failure-repair-20261208')
    manifest_file = directory / 'manifest.json'
    if args.action == 'prepare':
        assert run('findmnt', '-no', 'UUID', '/mnt/data-disk') == '3e8ac4e8-7770-456d-9e89-2ec5dd405fa8'
        assert shutil.disk_usage('/mnt/data-disk').free > 20 * 1024**3
        source = Path(__file__).resolve().parents[1]
        revision = run('git', '-C', str(source), 'rev-parse', 'HEAD')
        assert revision == args.sha and not run('git', '-C', str(source), 'status', '--porcelain', '--untracked-files=no')
        previous = CURRENT.resolve(strict=True)
        expected_core = COMPACT_HASH if args.media_selection else BASE_HASH
        assert sha(previous / CORE) == expected_core, 'reconcile_concurrent_core_changes'
        if args.media_selection:
            assert sha(previous / MEDIA) == MEDIA_BASE, 'reconcile_concurrent_media_changes'
        directory.mkdir(mode=0o700, exist_ok=False)
        candidate = directory / 'candidate'
        shutil.copytree(previous, candidate, symlinks=True)
        shutil.copy2(source / CORE, candidate / CORE)
        py_compile.compile(str(candidate / CORE), doraise=True)
        if args.media_selection:
            shutil.copy2(source / MEDIA, candidate / MEDIA)
            py_compile.compile(str(candidate / MEDIA), doraise=True)
        with sqlite3.connect('file:/mnt/data-disk/pipeline-dispatch/dispatch.sqlite3?mode=ro', uri=True) as db:
            db.execute('BEGIN'); db.execute('SELECT count(*) FROM sqlite_master').fetchone()
            with sqlite3.connect(str(directory / 'dispatch-before.sqlite3')) as backup:
                db.backup(backup, pages=1024, sleep=.01)
        (directory / 'dispatch-before.sqlite3').chmod(0o600)
        manifest = dict(source=str(source), sha=revision, previous=str(previous), candidate=str(candidate),
                        original_core_sha256=expected_core, candidate_core_sha256=sha(candidate / CORE),
                        coordinator_pid=pid(UNIT), protected_pids={u: pid(u) for u in PROTECTED})
        if args.media_selection:
            manifest.update(original_media_sha256=MEDIA_BASE, candidate_media_sha256=sha(candidate / MEDIA))
        manifest_file.write_text(json.dumps(manifest, indent=2))
        print(json.dumps({'prepared': str(directory), 'sha': revision})); return
    m = json.loads(manifest_file.read_text())
    if m.get('candidate_media_sha256'):
        expected = m['original_media_sha256'] if args.action == 'activate' else m['candidate_media_sha256']
        assert sha(CURRENT / MEDIA) == expected
        assert sha(Path(m['candidate']) / MEDIA) == m['candidate_media_sha256']
    if args.action == 'activate':
        assert CURRENT.resolve() == Path(m['previous']) and sha(CURRENT / CORE) == m['original_core_sha256']
        assert sha(Path(m['candidate']) / CORE) == m['candidate_core_sha256']
        subprocess.run(['python3', HEALTH, 'snapshot', '--lane', 'coordinator', '--output',
                        str(directory / 'schedulers-before.json')], check=True)
        switch(m['candidate'])
        subprocess.run(['systemctl', 'restart', '--no-block', UNIT], check=True)
        print('Requested existing safe coordinator restart; live workers and ledgers retained.')
    elif args.action == 'verify':
        current_pid = pid(UNIT)
        assert run('systemctl', 'is-active', UNIT) == 'active'
        assert current_pid != m['coordinator_pid']
        assert Path('/proc/' + current_pid + '/cwd').resolve() == Path(m['candidate'])
        assert sha(CURRENT / CORE) == m['candidate_core_sha256']
        subprocess.run(['python3', HEALTH, 'restore', '--baseline', str(directory / 'schedulers-before.json'),
                        '--wait-seconds', '25', '--output', str(directory / 'schedulers-after.json')], check=True)
        print(json.dumps({'active': True, 'sha': m['sha'], 'pid': current_pid,
            'protected_pids_unchanged': {u: pid(u) == value for u, value in m['protected_pids'].items()}}))
    else:
        assert CURRENT.resolve() == Path(m['candidate']) and sha(CURRENT / CORE) == m['candidate_core_sha256']
        switch(m['previous'])
        subprocess.run(['systemctl', 'restart', '--no-block', UNIT], check=True)
        print('Code rollback requested through existing restart barrier; current business ledgers retained.')


if __name__ == '__main__': main()
