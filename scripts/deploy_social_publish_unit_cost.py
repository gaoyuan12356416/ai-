"""Scoped deployment/rollback; source must be extracted from a verified Git commit."""
import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

MAIN = Path('/root/drama_material_service')
COMPUTE = Path('/mnt/data-disk/gpu-backend-offload-20261123/social96/current')
COST = Path('/opt/social-publish-cost/current')
FILES = ['features/social_analytics/report.py', 'features/social_analytics/publishing_costs.py']
STATIC = ['static/social-analytics.' + ext for ext in ('css', 'js', 'html')]
UNITS = ['social-publish-cost-refresh.' + ext for ext in ('service', 'timer')]
SCHEDULERS = '/opt/publish-scheduler-health/current/scripts/publish_scheduler_health.py'


def run(*args, **kw):
    return subprocess.run([str(a) for a in args], check=True, **kw)


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest() if Path(path).exists() else None


def save(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2))


def replace_file(source, target):
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + '.unit-cost-new')
    shutil.copy2(source, tmp)
    os.replace(tmp, target)


def swap(link, target):
    link.parent.mkdir(parents=True, exist_ok=True)
    tmp = link.with_name(link.name + '.unit-cost-new')
    tmp.symlink_to(target)
    os.replace(tmp, link)


def runtime(candidate, revision):
    meta = candidate / 'runtime.json'
    value = json.loads(meta.read_text())
    value['compute_revision'] = revision
    for file in FILES:
        path = (MAIN / file).resolve()
        stat = path.stat()
        value['primary_file_stats'][str(path)] = [stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns]
    save(meta, value)


def apply(source, base, revision):
    uuid = subprocess.check_output(['findmnt', '-no', 'UUID', '/mnt/data-disk'], text=True).strip()
    assert uuid == '3e8ac4e8-7770-456d-9e89-2ec5dd405fa8'
    assert shutil.disk_usage('/mnt/data-disk').free > 1024 ** 3
    backup = base / 'backup'
    assert not (backup / 'manifest.json').exists(), 'Deployment already initialized; inspect before retry.'
    backup.mkdir(parents=True)
    old = COMPUTE.resolve()
    candidate = base / 'compute'
    if not candidate.exists():
        shutil.copytree(old, candidate, symlinks=True)
    for file in FILES + ['features/social_analytics/prepared_views.py']:
        replace_file(source / file, candidate / file)
    pairs = [(source / file, MAIN / file) for file in FILES + STATIC]
    pairs += [(source / file, Path('/usr/share/nginx/html') / Path(file).name) for file in STATIC]
    pairs += [(source / 'deploy' / name, Path('/etc/systemd/system') / name) for name in UNITS]
    items = []
    for i, (src, target) in enumerate(pairs):
        previous = backup / ('file-' + str(i))
        if target.exists():
            shutil.copy2(target, previous)
        items.append(dict(path=str(target), backup=str(previous), old=digest(target), new=digest(src)))
    record = dict(revision=revision, old_compute=str(old), compute=str(candidate), files=items,
                  old_cost=str(COST.resolve()) if COST.exists() else None)
    save(backup / 'manifest.json', record)
    run('python3', '-B', '-m', 'features.social_analytics.cost_snapshot', '--output', base / 'acceptance-cost.json', cwd=source)
    result = json.loads((base / 'acceptance-cost.json').read_text())
    assert result['records'], 'No cost sources were collected'
    print(json.dumps({'stage':'cost_sources', 'records':len(result['records']), 'errors':result['errors']}), flush=True)
    run('systemd-analyze', 'verify', *(source / 'deploy' / name for name in UNITS))
    # The normal API stop handler protects its own in-flight work.
    run('python3', SCHEDULERS, 'snapshot', '--lane', 'youtube', '--output', backup / 'schedulers-before.json')
    for src, target in pairs:
        replace_file(src, target)
    runtime(candidate, revision)
    data = Path('/mnt/data-disk/social-publish-cost')
    data.mkdir(exist_ok=True, mode=0o750)
    replace_file(base / 'acceptance-cost.json', data / 'current.json')
    swap(COST, source)
    swap(COMPUTE, candidate)
    run('systemctl', 'daemon-reload')
    run('systemctl', 'restart', 'ai-backend-social96-compute.service', 'drama-material-api.service')
    run('python3', SCHEDULERS, 'restore', '--baseline', backup / 'schedulers-before.json',
        '--wait-seconds', '25', '--output', backup / 'schedulers-after.json')
    run('systemctl', 'enable', '--now', 'social-publish-cost-refresh.timer')
    run('systemctl', 'start', 'social-publish-cost-refresh.service')
    run('systemctl', 'is-active', 'ai-backend-social96-compute.service', 'drama-material-api.service', 'social-publish-cost-refresh.timer')
    print(json.dumps({'stage':'activated','revision':revision,'rollback':str(base / 'source/scripts/deploy_social_publish_unit_cost.py')}), flush=True)


def rollback(base, check=False):
    manifest = json.loads((base / 'backup/manifest.json').read_text())
    assert COMPUTE.resolve() == Path(manifest['compute']), 'A newer compute release is active'
    mirror_path = base / 'backup/mirror/manifest.json'
    mirror = json.loads(mirror_path.read_text()) if mirror_path.exists() else None
    if mirror:
        assert COST.resolve() == Path(mirror['source']), 'A newer cost collector is active'
        assert digest(base / 'backup/mirror/service') == mirror['unit_old']
    for item in manifest['files']:
        expected = item['new']
        if mirror and item['path'] == '/etc/systemd/system/social-publish-cost-refresh.service':
            assert expected == mirror['unit_old'], 'The mirror backup belongs to a different release'
            expected = mirror['unit_new']
        assert digest(item['path']) == expected, 'A newer file is installed: ' + item['path']
        assert digest(item['backup']) == item['old']
    if check:
        print('Rollback files and active release verified')
        return
    run('python3', SCHEDULERS, 'snapshot', '--lane', 'youtube', '--output', base / 'backup/rollback-schedulers-before.json')
    run('systemctl', 'disable', '--now', 'social-publish-cost-refresh.timer')
    run('systemctl', 'stop', 'social-publish-cost-refresh.service')
    for item in manifest['files']:
        target = Path(item['path'])
        if item['old'] is None:
            target.unlink()
        else:
            replace_file(Path(item['backup']), target)
    old = Path(manifest['old_compute'])
    restored = base / 'rollback-compute'
    shutil.copytree(old, restored, symlinks=True)
    value = json.loads((restored / 'runtime.json').read_text())
    for file in FILES:
        path = (MAIN / file).resolve()
        if str(path) in value['primary_file_stats'] and path.exists():
            stat = path.stat()
            value['primary_file_stats'][str(path)] = [stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns]
    save(restored / 'runtime.json', value)
    swap(COMPUTE, restored)
    if manifest['old_cost']:
        swap(COST, manifest['old_cost'])
    else:
        COST.unlink()
    run('systemctl', 'daemon-reload')
    run('systemctl', 'restart', 'ai-backend-social96-compute.service', 'drama-material-api.service')
    run('python3', SCHEDULERS, 'restore', '--baseline', base / 'backup/rollback-schedulers-before.json',
        '--wait-seconds', '25', '--output', base / 'backup/rollback-schedulers-after.json')
    print('Rolled back code; publishing receipts, income and cost snapshots retained')


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=['apply', 'rollback', 'check-rollback'])
    parser.add_argument('--base', type=Path, required=True)
    parser.add_argument('--revision')
    args = parser.parse_args()
    if args.action == 'apply':
        assert args.revision
        apply(Path(__file__).resolve().parents[1], args.base, args.revision)
    else:
        rollback(args.base, args.action == 'check-rollback')
