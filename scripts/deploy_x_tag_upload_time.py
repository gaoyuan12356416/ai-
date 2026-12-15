"""Stage the GitHub version on the current X Tag release and switch its selector only."""
import argparse
from contextlib import closing
import hashlib
import json
from pathlib import Path
import shutil
import sqlite3
import sys

SOURCE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SOURCE))
from scripts import deploy_mobo_upcoming as owner
from scripts import deploy_hit_drama as release
from scripts.deploy_pipeline_runtime import atomic_copy

BASE = '852236624a2cadb709670050e047b3c1ac213255'
LINK, _, DB = release.settings('x')
STATIC = ('material-product-picker.js', 'x-tag-template-layout.css',
          'x-tag-auto-publish-template.js', 'x-tag-auto-publish-template.html')
PREFILTER = 'x_tag_metric_prefilter.py'
LAUNCH = Path('/mnt/data-disk/x-selection-prefilter-20261208/source-1cee8c1a/scripts')


def original(name, rev=BASE):
    return hashlib.sha256(owner.git('show', rev + ':' + name).stdout).hexdigest()


def stage(folder, commit):
    if (release.run('findmnt', '-rn', '-o', 'UUID', '--mountpoint', owner.DATA)
            != '3e8ac4e8-7770-456d-9e89-2ec5dd405fa8' or not folder.is_relative_to(owner.DATA)
            or shutil.disk_usage(owner.DATA).free < DB.stat().st_size * 3 + 1024**3):
        raise RuntimeError('check deployment path and data disk')
    previous = LINK.resolve(strict=True)
    candidate, backup = folder / 'candidate', folder / 'backups'
    folder.mkdir(mode=0o755)
    folder.chmod(0o755)
    backup.mkdir(mode=0o700)
    info = dict(platform='x', commit=commit, previous=str(previous), candidate=str(candidate),
                previous_image=owner.runtime_image(previous), files={}, public={}, status='prepared')
    shutil.copytree(previous, candidate, symlinks=True,
                    ignore=shutil.ignore_patterns('__pycache__', '*.pyc', '.git'))
    owner.preserve_tree_owners(previous, candidate)
    # The installed launcher inserts X_TAG_SELECTION_BASE ahead of its own directory.
    # Package the matching prefilter in that base so rollback restores both together.
    if release.sha(LAUNCH / PREFILTER) != original('scripts/' + PREFILTER):
        raise RuntimeError('external prefilter changed')
    names = owner.git('diff', '--name-only', BASE, commit, '--', 'features').stdout.decode().splitlines()
    for name in names + ['scripts/' + PREFILTER] + ['static/' + f for f in STATIC]:
        target = PREFILTER if name == 'scripts/' + PREFILTER else name
        old, new = owner.inside(previous, target), owner.inside(candidate, target)
        before = release.sha(old)
        expected = '' if target in (PREFILTER, 'features/material_upload_time.py') else original(name)
        if name.endswith('template.html') and before != expected:
            # The runtime copy predates the public navigation cache keys.
            expected = original(name, BASE + '^')
        if old.is_symlink() or before != expected:
            raise RuntimeError('unexpected X source: ' + name)
        if before:
            (backup / target).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(old, backup / target)
        if target.endswith('.py'):
            compile((SOURCE / name).read_bytes(), name, 'exec')
        atomic_copy(SOURCE / name, new)
        info['files'][target] = dict(before=before, after=release.sha(new))
    for label, root in [('main', release.MAIN), ('web', release.WEB)]:
        (backup / label).mkdir()
        for name in STATIC:
            current = root / name
            if current.is_symlink() or release.sha(current) != original('static/' + name):
                raise RuntimeError('public editor changed: ' + str(current))
            saved = backup / label / name
            shutil.copy2(current, saved)
            info['public'][str(current)] = dict(before=release.sha(saved), backup=str(saved),
                                                after=release.sha(candidate / 'static' / name))
    info['candidate_image'] = owner.runtime_image(candidate)
    owner.verify_images(info)
    owner.fb.backup(DB, backup / 'auto.sqlite3')
    owner.manifest_write(folder, info)
    return info


def compatible(db):
    # The previous selector cannot honor newly configured upload restrictions.
    with closing(sqlite3.connect(db.as_uri() + '?mode=ro', uri=True)) as conn:
        rows = conn.execute("""SELECT v.config_json FROM x_auto_template_version v
            JOIN (SELECT id, current_version FROM x_auto_template WHERE deleted_at_utc=''
                  UNION SELECT template_id, template_version FROM x_auto_run WHERE status IN ('queued','running')
                 ) r ON v.template_id=r.id AND v.version=r.current_version""")
        for row in rows:
            config = json.loads(row[0])
            if config.get('material_rule', {}).get('upload_time') or '社媒moboreel' in config.get('material_products', []):
                raise RuntimeError('new template scope in use, preserve a compatible selector')


def switch(folder, commit, rollback):
    info = json.loads((folder / 'manifest.json').read_text())
    if info['commit'] != commit or info['status'] != ('active' if rollback else 'prepared'):
        raise RuntimeError('check deployment manifest')
    release.verify_current(info, rollback)
    owner.verify_images(info)
    release.health(18843)
    for name, entry in info['public'].items():
        if release.sha(name) not in (entry['before'], entry['after']) or release.sha(entry['backup']) != entry['before']:
            raise RuntimeError('check editor backup and public files: ' + name)
    owner.X_TRIGGERS = (*owner.X_TRIGGERS, 'x-tag-selection-watchdog.timer')
    owner.switch_x(folder, info, rollback, rollback_check=compatible)
    for filename in STATIC:  # publish versioned scripts before the editor HTML
        for root in (release.MAIN, release.WEB):
            target = root / filename
            entry = info['public'][str(target)]
            src = Path(entry['backup']) if rollback else LINK / 'static' / filename
            if release.sha(target) not in (entry['before'], entry['after']):
                raise RuntimeError('concurrent change: ' + str(target))
            atomic_copy(src, target)
            if release.sha(target) != entry['before' if rollback else 'after']:
                raise RuntimeError('verify public file: ' + str(target))
    return info


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('stage', 'apply', 'rollback'))
    parser.add_argument('folder', type=Path)
    args = parser.parse_args()
    folder = args.folder.resolve()
    commit = owner.verify_source(SOURCE, 'HEAD')
    info = stage(folder, commit) if args.action == 'stage' else switch(folder, commit, args.action == 'rollback')
    print(info['status'], commit, LINK.resolve())
