"""Install only rank metadata and static assets; retain all running services."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess

SOURCE = Path(__file__).resolve().parents[1]
BASE = '2d368c93c06e0a8502ab2e8a028f065c7ccddc42'
MAIN = Path('/root/drama_material_service')
CATALOG = Path('/opt/drama-catalog/current')
WEB = Path('/usr/share/nginx/html')
ASSETS = ['drama-pay-rank.html', 'drama-pay-rank.js', 'drama-pay-rank.css']
METADATA = 'features/drama_pay_rank/metadata.py'


def run(*args):
    return subprocess.check_output(args, text=True).strip()


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def atomic(path, content):
    path = Path(path)
    temp = path.with_name(path.name + '.english-next')
    temp.write_bytes(content)
    shutil.copystat(path, temp)
    temp.replace(path)


def apply(folder):
    assert run('findmnt', '-rn', '-o', 'UUID', '--mountpoint', '/mnt/data-disk') == '3e8ac4e8-7770-456d-9e89-2ec5dd405fa8'
    assert not run('git', '-C', str(SOURCE), 'status', '--porcelain'), 'source_dirty'
    commit = run('git', '-C', str(SOURCE), 'rev-parse', 'HEAD')
    assert run('git', '-C', str(SOURCE), 'branch', '-r', '--contains', commit), 'source_not_fetched_from_remote'
    targets = {root / METADATA: METADATA for root in (MAIN, CATALOG.resolve())}
    targets.update({root / name: 'static/' + name for root in (MAIN / 'static', WEB) for name in ASSETS})
    for target, name in targets.items():
        expected = subprocess.check_output(['git', '-C', str(SOURCE), 'show', BASE + ':' + name])
        if name == 'static/drama-pay-rank.html':
            # Preserve the independently deployed shared navigation revision.
            expected = expected.replace(b'/quick-nav.js?v=20261113rank1', b'/quick-nav.js?v=43969bd46e10')
        assert target.read_bytes() == expected, 'live_file_changed:' + str(target)
    folder.mkdir(parents=True, exist_ok=False)
    folder.chmod(0o700)
    manifest = dict(commit=commit, source=str(SOURCE), catalog=str(CATALOG.resolve()), files={},
                    main_pid=run('systemctl', 'show', 'drama-material-api.service', '-p', 'MainPID', '--value'))
    with sqlite3.connect('/mnt/data-disk/drama-pay-rank/rank.sqlite3') as source_db:
        with sqlite3.connect(str(folder / 'rank-before.sqlite3')) as backup_db:
            source_db.backup(backup_db)
    for i, (target, name) in enumerate(targets.items()):
        backup = folder / ('before-' + str(i))
        shutil.copy2(target, backup)
        manifest['files'][str(target)] = dict(backup=str(backup), before=sha(target), after=sha(SOURCE / name))
    (folder / 'manifest.json').write_text(json.dumps(manifest, indent=2))
    for target, name in targets.items():
        atomic(target, (SOURCE / name).read_bytes())
    assert all(sha(path) == row['after'] for path, row in manifest['files'].items())
    assert manifest['main_pid'] == run('systemctl', 'show', 'drama-material-api.service', '-p', 'MainPID', '--value')
    print(json.dumps(dict(status='installed', commit=commit, backup=str(folder), restarted=False)))


def rollback(folder):
    manifest = json.loads((folder / 'manifest.json').read_text())
    for path, row in manifest['files'].items():
        assert sha(path) == row['after'], 'live_file_changed:' + path
    for path, row in manifest['files'].items():
        atomic(path, Path(row['backup']).read_bytes())
    print(json.dumps(dict(status='rolled_back', data_preserved=True, restarted=False)))


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=('apply', 'rollback'))
    parser.add_argument('--folder', type=Path, required=True)
    args = parser.parse_args()
    (apply if args.action == 'apply' else rollback)(args.folder)
