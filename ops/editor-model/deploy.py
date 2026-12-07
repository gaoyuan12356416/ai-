"""Switch only the editor model adapter and unit; retain current business data."""
import argparse
from contextlib import closing
from datetime import datetime, timezone
import importlib.util
import json
from pathlib import Path
import sqlite3
import sys

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO/'ops/editor-performance'))
import deploy as editor

ROOT = Path('/mnt/data-disk/editor-model-repair-20261207')
UNIT = Path('/etc/systemd/system/ai-video-editing.service')


def save(path, value):
    editor.atomic(path, json.dumps(value, indent=2).encode())
    path.chmod(0o600)


def stage(base, version):
    if editor.cmd('findmnt', '-no', 'UUID', '--target', '/mnt/data-disk') != '3e8ac4e8-7770-456d-9e89-2ec5dd405fa8':
        raise RuntimeError('Data disk is unavailable')
    if editor.cmd('git', '-C', REPO, 'rev-parse', 'HEAD') != version or editor.cmd('git', '-C', REPO, 'status', '--porcelain'):
        raise RuntimeError('Need a clean exact GitHub checkout')
    if not editor.cmd('git', '-C', REPO, 'branch', '-r', '--contains', version):
        raise RuntimeError('Fetch the committed GitHub version first')
    previous = editor.CURRENT.resolve()
    before = editor.blob(REPO, base, 'deploy/ai-video-editing.service')
    after = editor.blob(REPO, version, 'deploy/ai-video-editing.service')
    if previous.name != base or UNIT.read_bytes() != before:
        raise RuntimeError('Concurrent editor release or unit change')
    folder = ROOT/'backups'/datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    folder.mkdir(parents=True, mode=0o700)
    with closing(sqlite3.connect(editor.DB.as_uri()+'?mode=ro', uri=True)) as source:
        with closing(sqlite3.connect(folder/'editor-before.sqlite3')) as target:
            source.backup(target)
    (folder/'editor-before.sqlite3').chmod(0o600)
    (folder/'unit.before').write_bytes(before)
    (folder/'unit.after').write_bytes(after)
    editor.ROOT = ROOT
    release = editor.prepare_release(REPO, base, version, previous)
    record = dict(role='cpu', repo=str(REPO), base=base, version=version,
                  current=str(editor.CURRENT), previous=str(previous), release=str(release),
                  state='prepared', before_pid=editor.cmd('systemctl', 'show', editor.UNIT, '-p', 'MainPID', '--value'))
    manifest = folder/'manifest.json'
    save(manifest, record)
    print('prepared_manifest='+str(manifest), flush=True)
    return manifest


def activate(manifest, rollback=False):
    record = json.loads(manifest.read_text())
    expected = Path(record['release'] if rollback else record['previous'])
    if editor.CURRENT.resolve() != expected:
        raise RuntimeError('Concurrent editor release')
    before = (manifest.parent/('unit.after' if rollback else 'unit.before')).read_bytes()
    after = (manifest.parent/('unit.before' if rollback else 'unit.after')).read_bytes()
    if UNIT.read_bytes() != before:
        raise RuntimeError('Concurrent editor unit change')
    spec = importlib.util.spec_from_file_location('editor_cpu_switch', REPO/'ops/editor-gpu-cos/deploy.py')
    helper = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(helper)
    editor.atomic(UNIT, after)
    try:
        # Existing switch freezes admission only long enough to check affected
        # CPU work, and resumes unchanged when busy. Never force a running job.
        helper.switch(record, manifest, rollback)
    except BaseException:
        if editor.CURRENT.resolve() == expected:
            editor.atomic(UNIT, before)
        raise


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['install', 'resume', 'rollback'])
    parser.add_argument('--base')
    parser.add_argument('--version')
    parser.add_argument('--manifest', type=Path)
    args = parser.parse_args()
    manifest = stage(args.base, args.version) if args.action == 'install' else args.manifest
    if manifest is None:
        parser.error('--manifest is required')
    activate(manifest, args.action == 'rollback')
