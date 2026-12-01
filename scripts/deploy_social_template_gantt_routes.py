"""Update only the two read gateways; no publishing process is restarted."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import os

COMPUTE = Path('/mnt/data-disk/gpu-backend-offload-20261123/social96/current')
BACKUP = Path('/mnt/data-disk/gpu-backend-offload-20261123/gateway-blue-current')
RELATIVE = 'features/gpu_offload/gateway.py'
SERVICES = ['ai-backend-social96-compute.service', 'ai-backend-offload-gateway@blue.service']


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def replace(source, target):
    temporary = target.with_name(target.name + '.gantt-route-new')
    shutil.copy2(source, temporary)
    os.replace(temporary, target)


def restart():
    # These read-only workers have After=main API, but do not require it to stop.
    # The existing API can continue authenticating reads while its jobs drain.
    for service in SERVICES:
        subprocess.run(['systemctl', '--job-mode=ignore-dependencies', 'restart', service], check=True)
        subprocess.run(['systemctl', 'is-active', service], check=True)


def apply(base, source, revision):
    assert not (base / 'manifest.json').exists()
    base.mkdir(parents=True, exist_ok=True)
    targets = [COMPUTE.resolve() / RELATIVE, BACKUP.resolve() / RELATIVE]
    expected = ['727fe8aa153c015a57eb51937e6aee8d40a7023d', '4ea7fa7dd1358631359c252447402b32fd2f6f25']
    items = []
    for index, target in enumerate(targets):
        assert subprocess.check_output(['git', 'hash-object', str(target)], text=True).strip() == expected[index], 'Concurrent gateway change'
        backup = base / ('gateway-' + str(index) + '.py')
        shutil.copy2(target, backup)
        items.append(dict(path=str(target), backup=str(backup), old=digest(target), new=digest(source / RELATIVE)))
    runtime = COMPUTE.resolve() / 'runtime.json'
    shutil.copy2(runtime, base / 'runtime.json')
    record = dict(revision=revision, files=items, runtime=str(runtime), runtime_old=digest(runtime))
    for item in items:
        replace(source / RELATIVE, Path(item['path']))
    value = json.loads(runtime.read_text())
    value['compute_revision'] = revision
    value['gateway_revision'] = revision
    runtime.write_text(json.dumps(value, ensure_ascii=False, indent=2))
    record['runtime_new'] = digest(runtime)
    (base / 'manifest.json').write_text(json.dumps(record, indent=2))
    restart()
    print('Activated template-only origin routing in primary and backup gateways.')


def rollback(base, check=False):
    record = json.loads((base / 'manifest.json').read_text())
    for item in record['files']:
        assert digest(item['path']) == item['new'], 'A newer gateway is installed'
        assert digest(item['backup']) == item['old']
    assert digest(record['runtime']) == record['runtime_new']
    if check:
        print('Gateway rollback verified.')
        return
    for item in record['files']:
        replace(Path(item['backup']), Path(item['path']))
    replace(base / 'runtime.json', Path(record['runtime']))
    restart()


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=['apply', 'rollback', 'check-rollback'])
    parser.add_argument('--base', required=True, type=Path)
    parser.add_argument('--revision')
    args = parser.parse_args()
    if args.action == 'apply':
        assert args.revision
        apply(args.base, Path(__file__).resolve().parents[1], args.revision)
    else:
        rollback(args.base, args.action == 'check-rollback')
