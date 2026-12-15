"""Deploy the X Tag selector only. The prior release reads the same task records."""
import argparse
import json
from pathlib import Path
import shutil
import subprocess
import sys

SOURCE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SOURCE))
from scripts import deploy_mobo_upcoming as owner
from scripts import deploy_hit_drama as release

owner.BASE = '6bf5f422343d4c9de15e9def9d501cdf04ad22e1'
LINK, _, DB = release.settings('x')
FILES = ['features/x_auto_posts/' + name + '.py' for name in
         ('core', 'publisher', 'selector', 'service', 'drama_limit')]


def stage(folder, commit):
    previous = LINK.resolve(strict=True)
    assert shutil.disk_usage(folder.parent).free > DB.stat().st_size * 3 + 1024**3
    assert Path('/proc',owner.fb.show('x-tag-auto.service','MainPID'),'cwd').resolve() == previous
    folder.mkdir()
    folder.chmod(0o755)
    candidate = folder / 'candidate'
    info = dict(platform='x',commit=commit,previous=str(previous),candidate=str(candidate),
                previous_image=owner.runtime_image(previous),files={},status='prepared')
    shutil.copytree(previous, candidate, symlinks=True,
                    ignore=shutil.ignore_patterns('__pycache__','*.pyc','.git'))
    owner.preserve_tree_owners(previous, candidate)
    for name in FILES:
        assert not (previous/name).is_symlink()
        assert (previous/name).is_file() == (name != 'features/x_auto_posts/drama_limit.py')
        if (previous/name).is_file():
            assert (previous/name).read_bytes() == owner.git('show',owner.BASE+':'+name).stdout, name
        info['files'][name] = owner.overlay(candidate, previous, folder, commit, name)
        assert release.sha(candidate/name) == release.sha(SOURCE/name)
        (candidate/name).chmod(0o644)
    for name in ('scripts/test_x_auto_post_selector.py','scripts/test_x_auto_post_store.py',
                 'tests/test_x_drama_limit.py'):
        release.atomic(owner.inside(candidate,name), (SOURCE/name).read_bytes())
    subprocess.run([sys.executable,'-B','-m','unittest','-q','tests.test_x_drama_limit',
                    'scripts.test_x_auto_post_selector','scripts.test_x_auto_post_store'],
                   cwd=candidate,check=True,timeout=150)
    info['candidate_image'] = owner.runtime_image(candidate)
    owner.verify_images(info)
    (folder/'backup').mkdir(mode=0o700)
    owner.fb.backup(DB, folder/'backup'/'auto.sqlite3')
    owner.manifest_write(folder, info)
    print('prepared', commit, candidate, flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('stage','apply','rollback'))
    parser.add_argument('folder', type=Path)
    args = parser.parse_args()
    folder = args.folder.resolve()
    assert folder.is_relative_to(owner.DATA)
    assert release.run('findmnt','-rn','-o','UUID','--mountpoint',owner.DATA)=='3e8ac4e8-7770-456d-9e89-2ec5dd405fa8'
    commit = owner.verify_source(SOURCE,'HEAD')
    if args.action == 'stage':
        stage(folder, commit)
    else:
        info = json.loads((folder/'manifest.json').read_text())
        rollback = args.action == 'rollback'
        assert info['commit'] == commit and info['status'] == ('active' if rollback else 'prepared')
        release.verify_current(info, rollback)
        owner.verify_images(info)
        release.health(18843)
        owner.X_TRIGGERS = (*owner.X_TRIGGERS, 'x-tag-selection-watchdog.timer')
        # Neither direction changes the format of any previously accepted plan.
        owner.switch_x(folder, info, rollback, rollback_check=lambda db: owner.verify_images(info))
        print(info['status'], commit, LINK.resolve())
