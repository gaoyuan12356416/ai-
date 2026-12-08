#!/usr/bin/env python3
"""Switch only the tag control API after its existing graceful request drain."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import time
import urllib.request

API = 'x-tag-auto.service'
RUNNER = 'x-tag-auto-runner.service'
TRIGGERS = ('x-tag-auto-runner.timer', 'x-tag-auto-runner.path')
PROTECTED = ('x-tag-post.service', 'x-post-automation.service', 'pipeline-coordinator.service')
DROPIN = Path('/etc/systemd/system/x-tag-auto.service.d/90-metric-prefilter.conf')
HEALTH = '/opt/publish-scheduler-health/current/scripts/publish_scheduler_health.py'


def run(*args):
    return subprocess.check_output(args, text=True).strip()


def show(unit, prop):
    return run('systemctl', 'show', unit, '-p', prop, '--value')


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=('prepare', 'drain', 'activate', 'rollback', 'verify'))
    parser.add_argument('--deployment', type=Path, required=True)
    args = parser.parse_args()
    directory = args.deployment.resolve()
    directory.relative_to('/mnt/data-disk/x-selection-prefilter-20261208')
    source = Path(__file__).resolve().parents[1]
    manifest_path = directory / 'manifest.json'
    if args.action == 'prepare':
        assert run('findmnt', '-no', 'UUID', '/mnt/data-disk') == '3e8ac4e8-7770-456d-9e89-2ec5dd405fa8'
        assert shutil.disk_usage('/mnt/data-disk').free > 2 * 1024**3
        assert show(API, 'ActiveState') == 'active'
        assert show(API, 'TimeoutStopUSec') == 'infinity'
        assert not run('git', '-C', str(source), 'status', '--porcelain', '--untracked-files=no')
        directory.mkdir(parents=True, exist_ok=False)
        base = Path('/opt/x-tag-publisher/current').resolve(strict=True)
        files = ['features/x_auto_posts/' + name + '.py' for name in
                 ('service', 'core', 'selector', 'repositories', 'publisher', 'selection_recovery')]
        files += ['features/x_tag_publish/' + name + '.py' for name in ('selection', 'policy', 'material_catalog')]
        manifest = {'source': str(source), 'base': str(base),
            'commit': run('git', '-C', str(source), 'rev-parse', 'HEAD'),
            'base_hashes': {name: sha(base / name) for name in files},
            'triggers': {u: show(u, 'ActiveState') for u in TRIGGERS},
            'protected_pids': {u: show(u, 'MainPID') for u in PROTECTED},
            'api_before': show(API, 'MainPID'), 'dropin_before': DROPIN.exists()}
        if DROPIN.exists():
            shutil.copy2(DROPIN, directory / 'dropin-before.conf')
        subprocess.run(['python3', HEALTH, 'snapshot', '--lane', 'x', '--output',
                        str(directory / 'schedulers-before.json')], check=True)
        dbpath = '/mnt/data-disk/x-tag-publisher/auto/x-auto-post.sqlite3'
        with sqlite3.connect('file:' + dbpath + '?mode=ro', uri=True) as db:
            with sqlite3.connect(str(directory / 'auto-before.sqlite3')) as backup:
                db.backup(backup, pages=1024)
            manifest['event_floor'] = db.execute('SELECT MAX(id) FROM x_auto_event').fetchone()[0]
        manifest_path.write_text(json.dumps(manifest, indent=2))
        print(json.dumps({'prepared': str(manifest_path)})); return
    manifest = json.loads(manifest_path.read_text())
    assert str(source) == manifest['source']
    if args.action == 'drain':
        for unit in TRIGGERS:
            run('systemctl', 'stop', unit)
        run('systemctl', 'stop', '--no-block', API)
        print(json.dumps({'draining': API, 'protected': PROTECTED})); return
    if args.action in ('activate', 'rollback'):
        assert show(API, 'MainPID') == '0', 'control_api_still_draining'
        assert show(RUNNER, 'MainPID') == '0', 'runner_still_finishing'
        if args.action == 'activate':
            base = Path(manifest['base'])
            assert Path('/opt/x-tag-publisher/current').resolve() == base, 'base_changed'
            assert all(sha(base / name) == value for name, value in manifest['base_hashes'].items()), 'base_changed'
            data = ('[Service]\nEnvironment=X_TAG_SELECTION_BASE=' + str(base)
                    + '\nExecStart=\nExecStart=/usr/bin/python3 '
                    + str(source / 'scripts/x_tag_selection_service.py') + '\n')
            tmp = DROPIN.with_suffix('.new'); tmp.write_text(data); tmp.chmod(0o644); tmp.replace(DROPIN)
            manifest['dropin_after_sha256'] = sha(DROPIN)
            manifest_path.write_text(json.dumps(manifest, indent=2))
        else:
            assert sha(DROPIN) == manifest['dropin_after_sha256'], 'dropin_changed'
            if manifest['dropin_before']:
                shutil.copy2(directory / 'dropin-before.conf', DROPIN)
            else:
                DROPIN.unlink()
        run('systemctl', 'daemon-reload')
        run('systemctl', 'start', API)
        for attempt in range(20):
            try:
                with urllib.request.urlopen('http://127.0.0.1:18843/health', timeout=2) as response:
                    assert response.status == 200
                break
            except OSError:
                if attempt == 19: raise
                time.sleep(.5)
        for unit, state in manifest['triggers'].items():
            if state == 'active': run('systemctl', 'start', unit)
        subprocess.run(['python3', HEALTH, 'restore', '--baseline',
            str(directory / 'schedulers-before.json'), '--wait-seconds', '25',
            '--output', str(directory / ('schedulers-' + args.action + '.json'))], check=True)
    print(json.dumps({'action': args.action, 'api_state': show(API, 'ActiveState'),
        'api_pid': show(API, 'MainPID'), 'commit': manifest['commit'],
        'triggers': {u: show(u, 'ActiveState') for u in TRIGGERS},
        'protected_pids_unchanged': {u: show(u, 'MainPID') == pid
                                   for u, pid in manifest['protected_pids'].items()}}))


if __name__ == '__main__': main()
