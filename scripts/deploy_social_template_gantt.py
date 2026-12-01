"""Scoped GitHub release of the social template chart, retaining all business data."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess

MAIN = Path('/root/drama_material_service')
LINK = Path('/mnt/data-disk/gpu-backend-offload-20261123/social96/current')
MODULES = ['features/social_analytics/' + name + '.py' for name in ('report', 'routes', 'template_timeline')]
STATIC = ['static/social-analytics.' + ext for ext in ('html', 'js', 'css')]
DROPIN = Path('/etc/systemd/system/ai-backend-social96-compute.service.d/60-template-history-read.conf')
SCHEDULERS = '/opt/publish-scheduler-health/current/scripts/publish_scheduler_health.py'


def run(*args, **kwargs):
    return subprocess.run([str(arg) for arg in args], check=True, **kwargs)


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest() if Path(path).is_file() else None


def save(path, value):
    Path(path).write_text(json.dumps(value, ensure_ascii=False, indent=2))


def replace(source, target):
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(target.name + '.gantt-new')
    shutil.copy2(source, temporary)
    os.replace(temporary, target)


def swap(target):
    temporary = LINK.with_name('current.gantt-new')
    temporary.symlink_to(target)
    os.replace(temporary, LINK)


def refresh_runtime(candidate, revision=None):
    path = candidate / 'runtime.json'
    value = json.loads(path.read_text())
    if revision:
        value['compute_revision'] = revision
    for relative in MODULES:
        live = (MAIN / relative).resolve()
        if live.exists():
            stat = live.stat()
            value['primary_file_stats'][str(live)] = [stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns]
        else:
            value['primary_file_stats'].pop(str(live), None)
    save(path, value)


def stage(base, source, revision):
    assert subprocess.check_output(['findmnt', '-no', 'UUID', '/mnt/data-disk'], text=True).strip() == '3e8ac4e8-7770-456d-9e89-2ec5dd405fa8'
    assert shutil.disk_usage('/mnt/data-disk').free > 1024**3
    candidate = base / 'compute'
    assert not candidate.exists(), 'Candidate already exists; inspect before retry.'
    old = LINK.resolve()
    shutil.copytree(old, candidate, symlinks=True)
    for relative in MODULES:
        replace(source / relative, candidate / relative)
    targets = [(relative, MAIN / relative) for relative in MODULES + STATIC]
    targets += [(relative, Path('/usr/share/nginx/html') / Path(relative).name) for relative in STATIC]
    targets.append(('deploy/social-template-history-read.conf', DROPIN))
    record = dict(revision=revision, old_compute=str(old), compute=str(candidate), files=[])
    for index, (relative, target) in enumerate(targets):
        if digest(target) == digest(source / relative):
            continue
        record['files'].append(dict(source=relative, path=str(target), old=digest(target), new=digest(source/relative), backup=str(base/'backup'/str(index))))
    save(base / 'stage.json', record)
    print(json.dumps(dict(staged=str(candidate), revision=revision)))


def apply(base, source):
    record = json.loads((base / 'stage.json').read_text())
    assert LINK.resolve() == Path(record['old_compute']), 'Concurrent compute release; rebase this candidate.'
    assert not (base / 'backup/manifest.json').exists(), 'Deployment already initialized.'
    for item in record['files']:
        assert digest(item['path']) == item['old'], 'Concurrent file update: ' + item['path']
        assert digest(source / item['source']) == item['new']
    (base/'backup').mkdir()
    for item in record['files']:
        if item['old'] is not None:
            shutil.copy2(item['path'], item['backup'])
    save(base / 'backup/manifest.json', record)
    run('python3', SCHEDULERS, 'snapshot', '--lane', 'youtube', '--output', base / 'backup/schedulers-before.json')
    for item in record['files']:
        replace(source / item['source'], Path(item['path']))
    candidate = Path(record['compute'])
    refresh_runtime(candidate, record['revision'])
    swap(candidate)
    if any(item['path'] == str(DROPIN) for item in record['files']):
        run('systemctl', 'daemon-reload')
    # Keep the independent reader serving while the API drains its in-flight jobs.
    run('systemctl', '--job-mode=ignore-dependencies', 'restart', 'ai-backend-social96-compute.service')
    run('systemctl', 'restart', 'drama-material-api.service')
    run('python3', SCHEDULERS, 'restore', '--baseline', base / 'backup/schedulers-before.json', '--wait-seconds', '25', '--output', base / 'backup/schedulers-after.json')
    run('systemctl', 'is-active', 'ai-backend-social96-compute.service', 'drama-material-api.service')
    save(base / 'activated.json', dict(revision=record['revision'], compute=str(candidate)))
    print('Activated template Gantt report; publication queues and snapshots retained.')


def rollback(base, check=False):
    record = json.loads((base / 'backup/manifest.json').read_text())
    assert LINK.resolve() == Path(record['compute']), 'A newer compute release is active.'
    for item in record['files']:
        assert digest(item['path']) == item['new'], 'Newer file installed: ' + item['path']
        assert digest(item['backup']) == item['old']
    if check:
        print('Rollback files and release verified.')
        return
    run('python3', SCHEDULERS, 'snapshot', '--lane', 'youtube', '--output', base / 'backup/rollback-schedulers-before.json')
    for item in record['files']:
        target = Path(item['path'])
        if item['old'] is None:
            target.unlink()
        else:
            replace(Path(item['backup']), target)
    restored = base / 'rollback-compute'
    shutil.copytree(record['old_compute'], restored, symlinks=True)
    refresh_runtime(restored)
    swap(restored)
    if any(item['path'] == str(DROPIN) for item in record['files']):
        run('systemctl', 'daemon-reload')
    run('systemctl', '--job-mode=ignore-dependencies', 'restart', 'ai-backend-social96-compute.service')
    run('systemctl', 'restart', 'drama-material-api.service')
    run('python3', SCHEDULERS, 'restore', '--baseline', base / 'backup/rollback-schedulers-before.json', '--wait-seconds', '25', '--output', base / 'backup/rollback-schedulers-after.json')
    print('Rolled back code; business facts and data retained.')


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=['stage', 'apply', 'rollback', 'check-rollback'])
    parser.add_argument('--base', required=True, type=Path)
    parser.add_argument('--revision')
    args = parser.parse_args()
    source = Path(__file__).resolve().parents[1]
    if args.action == 'stage':
        assert args.revision
        stage(args.base, source, args.revision)
    elif args.action == 'apply':
        apply(args.base, source)
    else:
        rollback(args.base, args.action == 'check-rollback')
