"""Scoped code-only installation; keep all publication ledgers and worker PIDs."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import urllib.request

REPO = Path(__file__).resolve().parents[2]
MAIN = Path('/root/drama_material_service')
WEB = Path('/usr/share/nginx/html')
API = 'drama-material-api.service'
HEALTH = '/opt/publish-scheduler-health/current/scripts/publish_scheduler_health.py'
FILES = ['features/youtube_auto_publish/templates.py', 'features/youtube_auto_publish/service.py',
         'static/youtube-publish.js', 'static/youtube-channels.js',
         'static/youtube-publish.html', 'static/youtube-channels.html']


def sha(data):
    return hashlib.sha256(data).hexdigest()


def run(*args):
    return subprocess.check_output([str(a) for a in args], text=True).strip()


def atomic(path, data):
    stat = path.stat()
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        temp = Path(handle.name)
        handle.write(data)
        handle.flush()
        os.fchmod(handle.fileno(), stat.st_mode & 0o7777)
        os.fchown(handle.fileno(), stat.st_uid, stat.st_gid)
        os.fsync(handle.fileno())
    try:
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def write_record(folder, record):
    (folder / 'manifest.json').write_text(json.dumps(record, indent=2) + '\n')


def snapshot(folder, phase):
    for lane in ('x', 'youtube'):
        run('python3', HEALTH, 'snapshot', '--lane', lane,
            '--output', folder / (phase + '-' + lane + '.json'))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=('apply', 'rollback'))
    parser.add_argument('--folder', required=True, type=Path)
    args = parser.parse_args()
    folder = args.folder.resolve()
    if run('findmnt', '-n', '-o', 'UUID', '/mnt/data-disk') != '3e8ac4e8-7770-456d-9e89-2ec5dd405fa8':
        raise RuntimeError('Expected mounted data disk is unavailable')
    if not folder.is_relative_to(Path('/mnt/data-disk')):
        raise ValueError('Backup must be on the data disk')
    if args.action == 'apply':
        folder.mkdir(parents=True, exist_ok=False)
        baseline = json.loads((Path(__file__).parent / 'baseline.json').read_text())
        entries = []
        for name in FILES:
            targets = [MAIN / name]
            if name.startswith('static/'):
                targets.append(WEB / Path(name).name)
            for target in targets:
                before = target.read_bytes()
                if sha(before) != baseline[name]:
                    raise RuntimeError('Live source changed; reconcile before installing: ' + str(target))
                entries.append(dict(source=name, target=str(target), before_sha=sha(before),
                                    after_sha=sha((REPO / name).read_bytes())))
        for number, entry in enumerate(entries):
            backup = folder / ('before-' + str(number))
            shutil.copy2(entry['target'], backup)
            entry['backup'] = str(backup)
        record = dict(commit=run('git', '-C', REPO, 'rev-parse', 'HEAD'), entries=entries,
                      phase='backed_up', api_before=run('systemctl', 'show', API, '-p', 'MainPID', '--value'),
                      worker_before=run('systemctl', 'show', 'youtube-auto-publish-worker.service', '-p', 'MainPID', '--value'))
        write_record(folder, record)
    else:
        record = json.loads((folder / 'manifest.json').read_text())
        for entry in record['entries']:
            if sha(Path(entry['target']).read_bytes()) != entry['after_sha']:
                raise RuntimeError('Later code drift; reconcile rollback: ' + entry['target'])
    phase = 'before' if args.action == 'apply' else 'rollback-before'
    snapshot(folder, phase)
    record['phase'] = args.action + '_activating'
    write_record(folder, record)

    def install(entry):
        source = REPO / entry['source'] if args.action == 'apply' else Path(entry['backup'])
        atomic(Path(entry['target']), source.read_bytes())

    for entry in record['entries']:
        if not entry['source'].startswith('static/'):
            install(entry)
    # Existing ExecStop drains only dependent work and keeps the old API serving.
    # Never cancel this restart or clear its hold to force completion.
    run('systemctl', 'restart', API)
    for lane in ('x', 'youtube'):
        result = run('python3', HEALTH, 'restore', '--baseline', folder / (phase + '-' + lane + '.json'),
                     '--wait-seconds', '25', '--output', folder / (args.action + '-after-' + lane + '.json'))
        (folder / (args.action + '-restore-' + lane + '.json')).write_text(result + '\n')
    for entry in record['entries']:
        if entry['source'].startswith('static/'):
            install(entry)
    expected = 'after_sha' if args.action == 'apply' else 'before_sha'
    for entry in record['entries']:
        if sha(Path(entry['target']).read_bytes()) != entry[expected]:
            raise RuntimeError('Installed checksum mismatch: ' + entry['target'])
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open('http://127.0.0.1:8787/api/ui/topbar', timeout=10) as response:
        if response.status != 200:
            raise RuntimeError('API health failed')
    record.update(phase=args.action + '_verified',
                  api_after=run('systemctl', 'show', API, '-p', 'MainPID', '--value'),
                  worker_after=run('systemctl', 'show', 'youtube-auto-publish-worker.service', '-p', 'MainPID', '--value'))
    write_record(folder, record)
    print(json.dumps(record), flush=True)


if __name__ == '__main__':
    main()
