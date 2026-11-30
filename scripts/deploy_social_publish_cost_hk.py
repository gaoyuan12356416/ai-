"""Overlay the verified report files on the existing HK read worker only."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

BASE = Path('/data/ai-backend-offload/social-publish-cost-20261130')
LINK = Path('/data/ai-backend-offload/read-current')
UNITS = ('ai-backend-offload-reader.service', 'social-report-prepare-views.service')
ENV = '[Service]\nEnvironment=SOCIAL_PUBLISH_COST_SNAPSHOT=/data/ai-backend-offload/reports/publishing-cost.json\n'


def run(*args):
    subprocess.run([str(x) for x in args], check=True)


def swap(target):
    temporary = LINK.with_name('read-current.unit-cost')
    temporary.symlink_to(target)
    os.replace(temporary, LINK)


def apply(source):
    backup = BASE / 'backup'
    backup.mkdir(parents=True)
    old = LINK.resolve()
    assert hashlib.sha256((old / 'features/gpu_offload/reader.py').read_bytes()).hexdigest() == '78d281c855527811266ffc15100f359d934cbace6ea47a3d12a0dbb51a1101c9'
    assert hashlib.sha256((old / 'features/social_analytics/report.py').read_bytes()).hexdigest() == '5ac0a2d85873dbe590829c220507fbb90b03ee6ce2f4139b77ffb05df4567aed'
    candidate = BASE / 'candidate'
    shutil.copytree(old, candidate, symlinks=True)
    for file in ('features/gpu_offload/reader.py', 'features/social_analytics/report.py',
                 'features/social_analytics/publishing_costs.py', 'features/social_analytics/prepared_views.py'):
        shutil.copy2(source / file, candidate / file)
    files = []
    for unit in UNITS:
        target = Path('/etc/systemd/system') / (unit + '.d/51-publishing-cost.conf')
        assert not target.exists(), 'A cost override already exists'
        target.parent.mkdir(exist_ok=True)
        files.append(str(target))
    (backup / 'manifest.json').write_text(json.dumps({'old':str(old),'new':str(candidate),'files':files}))
    for file in files:
        Path(file).write_text(ENV)
    run(sys.executable, '-m', 'py_compile', candidate / 'features/gpu_offload/reader.py', candidate / 'features/social_analytics/publishing_costs.py')
    swap(candidate)
    run('systemctl', 'daemon-reload')
    run('systemctl', 'restart', 'ai-backend-offload-reader.service')
    run('systemctl', 'is-active', 'ai-backend-offload-reader.service')


def rollback(check=False):
    value = json.loads((BASE / 'backup/manifest.json').read_text())
    assert LINK.resolve() == Path(value['new'])
    for file in value['files']:
        assert Path(file).read_text() == ENV
    if check:
        print('HK rollback verified')
        return
    for file in value['files']:
        Path(file).unlink()
    swap(value['old'])
    run('systemctl', 'daemon-reload')
    run('systemctl', 'restart', 'ai-backend-offload-reader.service')
    print('HK report code rolled back; all report facts retained')


if __name__ == '__main__':
    if sys.argv[1:] == ['apply']:
        apply(Path(__file__).resolve().parents[1])
    elif sys.argv[1:] in (['rollback'], ['check-rollback']):
        rollback(sys.argv[1] == 'check-rollback')
    else:
        raise SystemExit('Use apply, rollback or check-rollback')
