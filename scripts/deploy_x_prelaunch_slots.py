"""Overlay the selector patch on the running X Tag image. No task edits."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import sys

SOURCE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SOURCE))
from scripts import deploy_mobo_upcoming as owner
from scripts import deploy_hit_drama as release

FILES = ('features/x_auto_posts/core.py', 'features/x_auto_posts/selector.py',
         'features/x_tag_publish/release_coverage.py')
LINK, _, DB = release.settings('x')


def stage(folder, commit):
    previous = LINK.resolve(strict=True)
    if release.run('findmnt', '-rn', '-o', 'UUID', '--mountpoint', owner.DATA) != '3e8ac4e8-7770-456d-9e89-2ec5dd405fa8':
        raise RuntimeError('data disk unavailable')
    if not folder.is_relative_to(owner.DATA) or shutil.disk_usage(owner.DATA).free < DB.stat().st_size * 3 + 1024**3:
        raise RuntimeError('check deployment directory and disk space')
    candidate = folder / 'candidate'
    backup = folder / 'backups'
    folder.mkdir(mode=0o755)
    folder.chmod(0o755)
    backup.mkdir(mode=0o700)
    info = dict(platform='x', commit=commit, source=str(SOURCE), previous=str(previous),
                previous_image=owner.runtime_image(previous), candidate=str(candidate),
                files={}, status='prepared')
    shutil.copytree(previous, candidate, symlinks=True,
                    ignore=shutil.ignore_patterns('__pycache__', '*.pyc', '.git'))
    owner.preserve_tree_owners(previous, candidate)
    for name in FILES:
        before = hashlib.sha256(owner.git('show', commit+'^:'+name).stdout).hexdigest()
        old = owner.inside(previous, name)
        new = owner.inside(candidate, name)
        if old.is_symlink() or new.is_symlink() or release.sha(old) != before:
            raise RuntimeError('running source differs from patch base: '+name)
        raw = (SOURCE / name).read_bytes()
        compile(raw, name, 'exec')
        (backup / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(old, backup / name)
        new.write_bytes(raw)
        info['files'][name] = dict(before=before, after=release.sha(new))
    info['candidate_image'] = owner.runtime_image(candidate)
    owner.verify_images(info)
    owner.fb.backup(DB, backup / 'auto.sqlite3')
    owner.manifest_write(folder, info)
    return info


def switch(folder, commit, rollback):
    info = json.loads((folder / 'manifest.json').read_text())
    if info['commit'] != commit or info['status'] != ('active' if rollback else 'prepared'):
        raise RuntimeError('check deployment manifest')
    release.verify_current(info, rollback)
    owner.verify_images(info)
    release.health(18843)
    # The previous DW reader supports the same retry_wait format. The original
    # release must be able to process these tasks without undoing any receipts.
    def compatible(db):
        if db != DB or 'x_dw_prelaunch_wait' not in (Path(info['previous']) / FILES[-1]).read_text():
            raise RuntimeError('incompatible previous reader')

    owner.X_TRIGGERS = (*owner.X_TRIGGERS, 'x-tag-selection-watchdog.timer')
    owner.switch_x(folder, info, rollback, rollback_check=compatible)
    return info


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('stage', 'apply', 'rollback'))
    parser.add_argument('folder', type=Path)
    args = parser.parse_args()
    folder = args.folder.resolve()
    commit = owner.verify_source(SOURCE, 'HEAD')
    info = stage(folder, commit) if args.action == 'stage' else switch(folder, commit, args.action == 'rollback')
    print(info['status'], info['commit'], LINK.resolve())
