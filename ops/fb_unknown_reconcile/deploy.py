#!/usr/bin/env python3
"""Install a GET-only receipt lookup after the existing FB reconciliation job."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess

ROOT = Path(__file__).resolve().parents[2]
DROPIN = Path('/etc/systemd/system/fb-auto-post-reconcile.service.d/96-unknown-receipts.conf')
CURRENT = Path('/opt/fb-unknown-reconcile/current')
DB = Path('/mnt/data-disk/fb-auto-post-publisher/fb-auto-post.sqlite3')
UNIT = '''[Service]
# Optional GET-only receipt recovery must not fail normal known-ID reconciliation.
ExecStartPost=-/usr/bin/python3 /opt/fb-unknown-reconcile/current/worker.py --apply --max-tasks 20 --max-seconds 180
'''


def command(*args):
    return subprocess.check_output(args, text=True).strip()


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write_json(path, value):
    path.write_text(json.dumps(value, indent=2, ensure_ascii=False) + '\n')


def require(value, code):
    if not value:
        raise RuntimeError(code)


def check_disk(folder):
    require(command('findmnt', '-n', '-o', 'UUID', '--mountpoint', '/mnt/data-disk') ==
            '3e8ac4e8-7770-456d-9e89-2ec5dd405fa8', 'data_disk_not_mounted')
    require(Path('/mnt/data-disk') in folder.resolve().parents, 'deployment_must_use_data_disk')


def prepare(folder, commit):
    check_disk(folder)
    require(command('git', '-C', str(ROOT), 'rev-parse', 'HEAD') == commit, 'source_commit_mismatch')
    require(not command('git', '-C', str(ROOT), 'status', '--porcelain'), 'source_not_clean')
    require(not (folder / 'manifest.json').exists(), 'already_prepared')
    require(shutil.disk_usage('/mnt/data-disk').free > DB.stat().st_size + 100 * 1024 * 1024,
            'backup_space_insufficient')
    folder.mkdir(parents=True, exist_ok=True)
    backup = folder / 'backup'
    backup.mkdir(mode=0o700)
    with sqlite3.connect(DB.as_uri() + '?mode=ro', uri=True, timeout=15) as src:
        with sqlite3.connect(backup / 'before.sqlite3') as dst:
            src.backup(dst, pages=2048, sleep=0.05)
            require(dst.execute('PRAGMA quick_check').fetchone()[0] == 'ok', 'backup_invalid')
    os.chmod(backup / 'before.sqlite3', 0o600)
    code = folder / 'code'
    code.mkdir()
    shutil.copy2(Path(__file__).with_name('worker.py'), code / 'worker.py')
    manifest = {'commit': commit, 'worker_sha256': sha(code / 'worker.py'),
                'previous_current': str(CURRENT.resolve()) if CURRENT.exists() else '',
                'previous_dropin': DROPIN.read_text() if DROPIN.exists() else None,
                'owner_pid': command('systemctl', 'show', 'fb-auto-post-service.service', '-p', 'MainPID', '--value'),
                'backup': str(backup / 'before.sqlite3'), 'status': 'prepared'}
    write_json(folder / 'manifest.json', manifest)
    return manifest


def activate(folder):
    check_disk(folder)
    manifest = json.loads((folder / 'manifest.json').read_text())
    code = folder / 'code'
    require(sha(code / 'worker.py') == manifest['worker_sha256'], 'worker_drift')
    require((DROPIN.read_text() if DROPIN.exists() else None) == manifest['previous_dropin'], 'dropin_drift')
    require((str(CURRENT.resolve()) if CURRENT.exists() else '') == manifest['previous_current'], 'release_drift')
    CURRENT.parent.mkdir(parents=True, exist_ok=True)
    candidate = CURRENT.with_name('current.new')
    require(not candidate.exists() and not candidate.is_symlink(), 'temporary_link_exists')
    candidate.symlink_to(code)
    os.replace(candidate, CURRENT)
    DROPIN.parent.mkdir(parents=True, exist_ok=True)
    DROPIN.write_text(UNIT)
    subprocess.run(['systemctl', 'daemon-reload'], check=True)
    manifest['status'] = 'active'
    manifest['owner_pid_after'] = command('systemctl', 'show', 'fb-auto-post-service.service', '-p', 'MainPID', '--value')
    manifest['owner_pid_unchanged'] = manifest['owner_pid_after'] == manifest['owner_pid']
    write_json(folder / 'manifest.json', manifest)
    return manifest


def rollback(folder):
    manifest = json.loads((folder / 'manifest.json').read_text())
    require(DROPIN.exists() and DROPIN.read_text() == UNIT, 'dropin_changed_since_deployment')
    require(CURRENT.is_symlink() and CURRENT.resolve() == folder / 'code', 'release_changed_since_deployment')
    # Do not kill a running lookup. Removing the hook only affects future cycles.
    if manifest['previous_dropin'] is None:
        DROPIN.unlink()
    else:
        DROPIN.write_text(manifest['previous_dropin'])
    if manifest['previous_current']:
        candidate = CURRENT.with_name('current.rollback')
        candidate.symlink_to(manifest['previous_current'])
        os.replace(candidate, CURRENT)
    # Keep code and the current link readable for an already-started lookup.
    subprocess.run(['systemctl', 'daemon-reload'], check=True)
    manifest['status'] = 'rolled_back_hook'
    write_json(folder / 'manifest.json', manifest)
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['prepare', 'activate', 'rollback'])
    parser.add_argument('--folder', required=True, type=Path)
    parser.add_argument('--commit')
    args = parser.parse_args()
    folder = args.folder.resolve()
    result = prepare(folder, args.commit) if args.action == 'prepare' else globals()[args.action](folder)
    print(json.dumps(result, ensure_ascii=False))


if __name__ == '__main__':
    main()
