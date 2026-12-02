"""Scoped monitor overlay. Keep current ledgers and the installed restart barrier."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import py_compile
import shlex
import shutil
import subprocess

SERVICE = 'pipeline-coordinator.service'
CURRENT = Path('/opt/pipeline-dispatch/current')
HEALTH = '/opt/publish-scheduler-health/current/scripts/publish_scheduler_health.py'
VIEW = 'features/pipeline_dispatch/views.py'
ASSETS = ('pipeline-monitor.js', 'pipeline-monitor.html')
STATIC = (Path('/root/drama_material_service/static'), Path('/usr/share/nginx/html'))


def run(args):
    return subprocess.check_output(args, text=True).strip()


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def replace(target, source):
    temporary = target.with_name(target.name + '.monitor-counts-tmp')
    shutil.copy2(source, temporary)
    os.replace(temporary, target)


def switch(root):
    temporary = CURRENT.with_name('monitor-counts-next')
    temporary.symlink_to(root)
    os.replace(temporary, CURRENT)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=('prepare', 'activate', 'verify', 'rollback'))
    parser.add_argument('--directory', required=True)
    parser.add_argument('--sha')
    args = parser.parse_args()
    directory = Path(args.directory).resolve()
    if not directory.is_relative_to(Path('/mnt/data-disk')):
        raise ValueError('deployment_requires_data_disk')
    if run(['findmnt', '-no', 'UUID', '/mnt/data-disk']) != '3e8ac4e8-7770-456d-9e89-2ec5dd405fa8':
        raise ValueError('data_disk_not_mounted')
    manifest_path = directory / 'manifest.json'
    if args.action == 'prepare':
        source = Path(__file__).resolve().parents[1]
        sha = run(['git', '-C', str(source), 'rev-parse', 'HEAD'])
        if sha != args.sha or run(['git', '-C', str(source), 'status', '--porcelain']):
            raise ValueError('exact_clean_github_source_required')
        directory.mkdir(mode=0o700, exist_ok=False)
        previous = CURRENT.resolve()
        candidate = directory / 'candidate'
        shutil.copytree(previous, candidate, symlinks=True)
        targets = {}
        for name in (VIEW, *(f'static/{name}' for name in ASSETS)):
            shutil.copy2(source / name, candidate / name)
            targets[name] = digest(candidate / name)
        py_compile.compile(str(candidate / VIEW), doraise=True)
        files = []
        for index, root in enumerate(STATIC):
            for name in ASSETS:
                backup = directory / f'static-{index}-{name}'
                shutil.copy2(root / name, backup)
                files.append({'path': str(root / name), 'backup': str(backup), 'hash': digest(backup)})
        manifest = {'sha': sha, 'source': str(source), 'previous': str(previous),
                    'candidate': str(candidate), 'previous_view_hash': digest(previous / VIEW),
                    'target_hashes': targets, 'static': files,
                    'api_pid': run(['systemctl', 'show', 'drama-material-api.service', '-p', 'MainPID', '--value']),
                    'coordinator_pid': run(['systemctl', 'show', SERVICE, '-p', 'MainPID', '--value'])}
        manifest_path.write_text(json.dumps(manifest, indent=2))
        rollback = directory / 'rollback.sh'
        rollback.write_text('#!/bin/sh\nset -eu\nexec python3 ' + shlex.quote(str(Path(__file__).resolve())) +
                            ' rollback --directory ' + shlex.quote(str(directory)) + '\n')
        rollback.chmod(0o700)
        print(json.dumps({'prepared': str(directory), 'sha': sha, 'previous': str(previous)}))
        return
    manifest = json.loads(manifest_path.read_text())
    candidate = Path(manifest['candidate'])
    if args.action == 'activate':
        if CURRENT.resolve() != Path(manifest['previous']) or digest(CURRENT / VIEW) != manifest['previous_view_hash']:
            raise ValueError('coordinator_changed_since_prepare')
        for file in manifest['static']:
            if digest(file['path']) != file['hash']:
                raise ValueError('static_changed_since_prepare')
        for name, expected in manifest['target_hashes'].items():
            if digest(candidate / name) != expected:
                raise ValueError('candidate_changed')
        subprocess.run(['python3', HEALTH, 'snapshot', '--lane', 'coordinator', '--output',
                        str(directory / 'schedulers-before.json')], check=True)
        switch(candidate)
        for file in manifest['static']:
            target = Path(file['path'])
            replace(target, candidate / 'static' / target.name)
        subprocess.run(['systemctl', 'restart', '--no-block', SERVICE], check=True)
        print('Activation requested through the installed safe restart barrier.')
    elif args.action == 'verify':
        if CURRENT.resolve() != candidate or run(['systemctl', 'is-active', SERVICE]) != 'active':
            raise ValueError('coordinator_not_active_on_candidate')
        pid = run(['systemctl', 'show', SERVICE, '-p', 'MainPID', '--value'])
        if pid == manifest['coordinator_pid'] or Path('/proc/' + pid + '/cwd').resolve() != candidate:
            raise ValueError('candidate_not_loaded')
        subprocess.run(['python3', HEALTH, 'restore', '--baseline', str(directory / 'schedulers-before.json'),
                        '--wait-seconds', '25', '--output', str(directory / 'schedulers-after.json')], check=True)
        if run(['systemctl', 'show', 'drama-material-api.service', '-p', 'MainPID', '--value']) != manifest['api_pid']:
            raise ValueError('main_api_pid_changed')
        for name, expected in manifest['target_hashes'].items():
            if digest(CURRENT / name) != expected:
                raise ValueError('live_hash_mismatch')
        for file in manifest['static']:
            if digest(file['path']) != manifest['target_hashes']['static/' + Path(file['path']).name]:
                raise ValueError('static_hash_mismatch')
        print(json.dumps({'active': True, 'sha': manifest['sha'], 'pid': pid, 'main_api_unchanged': True}))
    else:
        if CURRENT.resolve() != candidate:
            raise ValueError('rollback_requires_this_release')
        switch(Path(manifest['previous']))
        for file in manifest['static']:
            replace(Path(file['path']), Path(file['backup']))
        subprocess.run(['systemctl', 'restart', '--no-block', SERVICE], check=True)
        print('Code rollback requested; current databases, receipts, leases and tokens retained.')


if __name__ == '__main__':
    main()
