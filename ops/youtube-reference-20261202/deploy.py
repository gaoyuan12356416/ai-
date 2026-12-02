"""Deploy only the verified YouTube reference host patch; retain live ledgers."""
import hashlib
import json
from pathlib import Path
import py_compile
import shutil
import subprocess
import sys
import time

LIVE = Path('/root/drama_material_service/features/youtube_auto_publish/reference.py')
SOURCE = Path(__file__).resolve().parents[2] / 'features/youtube_auto_publish/reference.py'
BASE = 'd3f733f8738a040fca5d8e3e374daa3f355df816268c85a5b8cadc1b7c7cf5ed'
HEALTH = '/opt/publish-scheduler-health/current/scripts/publish_scheduler_health.py'
UNITS = ['pipeline-youtube-comment-readback.service', 'youtube-auto-publish-worker.service', 'drama-material-api.service']

def run(args):
    return subprocess.check_output(args, text=True).strip()

def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()

def activate(backup, baseline):
    for unit in UNITS:
        print('graceful_restart ' + unit, flush=True)
        subprocess.run(['systemctl', 'restart', unit], check=True)
    for unit, was_active in baseline['dependent_active'].items():
        if was_active and subprocess.run(['systemctl', 'is-active', '--quiet', unit]).returncode:
            subprocess.run(['systemctl', 'start', unit], check=True)
    subprocess.run(['python3', HEALTH, 'restore', '--baseline', str(backup / 'schedulers-before.json'),
                    '--wait-seconds', '25', '--output', str(backup / 'schedulers-after.json')], check=True)
    result = {'sha256': sha(LIVE), 'active': {u: run(['systemctl', 'is-active', u]) for u in UNITS},
              'pids': {u: run(['systemctl', 'show', u, '-p', 'MainPID', '--value']) for u in UNITS}}
    (backup / 'result.json').write_text(json.dumps(result, indent=2))
    print(json.dumps(result), flush=True)

def main():
    action, directory = sys.argv[1:]
    backup = Path(directory).resolve()
    assert str(backup).startswith('/mnt/data-disk/youtube-reference-20261202/')
    assert run(['findmnt', '-n', '-o', 'UUID', '/mnt/data-disk']) == '3e8ac4e8-7770-456d-9e89-2ec5dd405fa8'
    if action == 'install':
        assert sha(LIVE) == BASE, 'live_reference_changed'
        py_compile.compile(str(SOURCE), doraise=True)
        backup.mkdir(parents=True, mode=0o700, exist_ok=False)
        shutil.copy2(LIVE, backup / 'reference.py')
        baseline = {'before': sha(LIVE), 'after': sha(SOURCE), 'time': time.time(),
                    'dependent_active': {u: subprocess.run(['systemctl', 'is-active', '--quiet', u]).returncode == 0
                                         for u in ['drama-material-job-worker.service', 'drama-youtube-publish-worker.service']},
                    'pids': {u: run(['systemctl', 'show', u, '-p', 'MainPID', '--value']) for u in UNITS}}
        (backup / 'manifest.json').write_text(json.dumps(baseline, indent=2))
        subprocess.run(['python3', HEALTH, 'snapshot', '--lane', 'youtube', '--output', str(backup / 'schedulers-before.json')], check=True)
        temp = LIVE.with_suffix('.deploy.tmp')
        shutil.copy2(SOURCE, temp)
        temp.replace(LIVE)
    elif action == 'rollback':
        baseline = json.loads((backup / 'manifest.json').read_text())
        assert sha(LIVE) == baseline['after'], 'newer_reference_change_present'
        temp = LIVE.with_suffix('.rollback.tmp')
        shutil.copy2(backup / 'reference.py', temp)
        temp.replace(LIVE)
    else:
        raise ValueError('invalid_action')
    activate(backup, baseline)

if __name__ == '__main__':
    main()
