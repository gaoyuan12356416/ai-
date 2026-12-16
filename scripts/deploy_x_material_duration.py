"""Install duration fallback only on the X Tag selection runtime."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

SOURCE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SOURCE))
from scripts import deploy_mobo_upcoming as owner
from scripts import deploy_hit_drama as release

owner.BASE = '9351a1b5db3ddc1e5c459c612663c0edf5d79f8c'
LINK, _, DB = release.settings('x')
FILES = ('features/x_tag_publish/selection.py', 'features/x_auto_posts/repositories.py',
         'features/x_posts/selector.py','features/x_video_publish/sources.py','features/material_duration.py')
COMPOSITE = {'features/x_video_publish/sources.py': '9e75c90e9024ff6136f47fbeae78fdba2ebb2e9dedfbadbc26176481dcbd71ee'}
SUITES = ('tests.test_x_material_duration_store','tests.test_x_material_coverage', 'tests.test_x_batch_material_limit',
          'tests.test_x_drama_limit', 'tests.test_x_mobo_upcoming', 'tests.test_x_mobo_paid_metrics',
          'scripts.test_x_auto_post_selector', 'scripts.test_x_auto_post_store',
          'scripts.test_x_auto_post_validation', 'scripts.test_x_auto_post_service',
          'scripts.test_x_auto_post_runner', 'tests.test_dw_x_coverage')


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
        if name == 'features/material_duration.py':
            assert not (previous/name).exists()
        elif name in COMPOSITE:
            assert release.sha(previous/name) == COMPOSITE[name]
        else:
            assert (previous/name).read_bytes() == owner.git('show',owner.BASE+':'+name).stdout, name
        info['files'][name] = owner.overlay(candidate, previous, folder, commit, name)
        if name not in COMPOSITE:
            assert release.sha(candidate/name) == release.sha(SOURCE/name)
        else:
            # In the composite runtime unrelated imports/queries differ. Verify exactly
            # the two selector insertions, no changes to unrelated runtime behavior.
            base = owner.git('show',owner.BASE+':'+name).stdout
            import difflib
            def changes(left,right):
                return [v for v in difflib.ndiff(left.decode().splitlines(),right.decode().splitlines())
                        if v.startswith(('+ ','- '))]
            assert changes((previous/name).read_bytes(),(candidate/name).read_bytes()) == changes(base,(SOURCE/name).read_bytes())
        (candidate/name).chmod(0o644)
    for suite in SUITES:
        name = suite.replace('.', '/') + '.py'
        if suite == 'scripts.test_x_auto_post_runner':
            # The installed Tag runner and its tests use port 18843 and
            # distinct locks. Keep that pair together on the composite image.
            assert (candidate/name).read_bytes() == (previous/name).read_bytes()
            continue
        release.atomic(owner.inside(candidate, name), (SOURCE/name).read_bytes())
    env = dict(os.environ, MOBOREELS_INSTITUTION_USER_ID='fixture',
               PYTHONPATH=str(candidate/'tests'),
               MOBOREELS_MACRO_ENV_FILE=str(folder/'unused-fixture.env'))
    subprocess.run([sys.executable, '-B', '-m', 'unittest', '-q', *SUITES],
                   env=env, cwd=candidate, check=True, timeout=180)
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
