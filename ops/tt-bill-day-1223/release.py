"""Scoped deploy from a verified source archive beside baseline/ and backup/."""
import os
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[3]
DATA = Path('/mnt/data-disk/tt-landing-analytics')
CODE = DATA / 'current'
BACKUP = ROOT / 'backup'
SOURCE = ROOT / 'source'
BASE = ROOT / 'baseline'
COLLECT = 'features/tt_landing/outcomes.py'
REPORT = 'features/tt_landing/report.py'
targets = [(CODE / k, k, BACKUP / k) for k in (COLLECT, REPORT)]
for name, folder in [('app','/root/drama_material_service/static'), ('nginx','/usr/share/nginx/html')]:
    for asset in ('tt-landing-report.js','social-analytics.html'):
        targets.append((Path(folder) / asset, 'static/' + asset, BACKUP / name / asset))


def require_same(path, expected):
    if path.read_bytes() != expected.read_bytes():
        raise SystemExit(f'File changed: {path}')


def install(src, dest):
    tmp = dest.with_name(f'.{dest.name}.tt-bill-{os.getpid()}')
    stat = dest.stat()
    shutil.copyfile(src, tmp)
    os.chown(tmp, stat.st_uid, stat.st_gid)
    os.chmod(tmp, stat.st_mode & 0o777)
    os.replace(tmp, dest)
    require_same(dest, src)


def main(action):
    if action == 'collect':
        for path, key, saved in targets:
            require_same(path, BASE / key)
        BACKUP.mkdir(mode=0o700)
        for path, key, saved in targets:
            saved.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, saved)
            require_same(saved, BASE / key)
        shutil.copy2(DATA / 'outcomes.json', BACKUP / 'outcomes.json')
        shutil.copytree(DATA / 'outcome-days', BACKUP / 'outcome-days')
        install(SOURCE / COLLECT, CODE / COLLECT)
        return
    if action not in ('publish', 'check-rollback', 'rollback'):
        raise SystemExit('Expected collect, publish, check-rollback or rollback')
    changes = []
    for path, key, saved in targets:
        require_same(saved, BASE / key)
        new = SOURCE / key
        if action == 'publish':
            require_same(path, new if key == COLLECT else saved)
            if key != COLLECT:
                changes.append((new, path))
        elif path.read_bytes() != saved.read_bytes():
            require_same(path, new)
            changes.append((saved, path))
    if action == 'check-rollback':
        print('Verified rollback files:',len(changes))
        return
    for src, dest in changes:
        install(src, dest)
    if any(dest == CODE / REPORT for _,dest in changes):
        subprocess.run(['systemctl','restart','tt-landing-report.service'],check=True)


if __name__ == '__main__':
    main(sys.argv[1])
