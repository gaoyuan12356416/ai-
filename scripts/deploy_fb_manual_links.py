"""Release the FB manual readback worker alone. Roll back code only."""
import argparse
from contextlib import closing
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys

# Same FB owner, drain and scheduler tools as the material-duration release.
import deploy_fb_candidate_queue as deploy

FILE = 'features/fb_video_publish/worker.py'
BASE = '49a9cb75d78d3438ab7b8f6aba44f4b5962408db'
TEST = 'tests/test_fb_manual_public_link.py'
run, sha, save = deploy.run, deploy.sha, deploy.save


def stage(folder):
    source = deploy.SOURCE
    commit = run('git', '-C', source, 'rev-parse', 'HEAD')
    assert run('git', '-C', source, 'branch', '-r', '--contains', commit)
    assert not run('git', '-C', source, 'status', '--porcelain', '--untracked-files=no')
    previous = deploy.LINK.resolve()
    before, after = deploy.digest(BASE, FILE), deploy.digest(commit, FILE)
    assert not (previous / FILE).is_symlink() and sha(previous / FILE) == before
    assert shutil.disk_usage(folder.parent).free > 2 * Path(deploy.DB).stat().st_size
    folder.mkdir()
    backup = folder / 'backup'
    backup.mkdir(mode=0o700)
    candidate = folder / 'candidate'
    candidate.mkdir()
    run('cp', '-a', '--reflink=auto', str(previous) + '/.', candidate, timeout=180)
    for name in (FILE, TEST):
        assert (candidate / name).resolve().is_relative_to(candidate)
        deploy.atomic(candidate / name, (source / name).read_bytes())
        assert sha(candidate / name) == deploy.digest(commit, name)
    with (folder / 'tests.log').open('w') as log:
        subprocess.run([sys.executable, '-B', '-m', 'unittest', 'discover', '-s', 'tests', '-p', Path(TEST).name, '-v'], cwd=candidate,
                       stdout=log, stderr=subprocess.STDOUT, check=True, timeout=120)
    assert 'Ran 0 tests' not in (folder / 'tests.log').read_text()
    print('candidate tests passed', flush=True)
    with closing(sqlite3.connect('file:' + deploy.DB + '?mode=ro', uri=True)) as db, \
            closing(sqlite3.connect(backup / 'ledger-before.sqlite3')) as dst:
        db.backup(dst)
        assert dst.execute('SELECT 1 FROM fb_video_task LIMIT 1').fetchone()
    (backup / 'ledger-before.sqlite3').chmod(0o600)
    save(folder / 'manifest.json', dict(commit=commit, previous=str(previous), candidate=str(candidate),
         files={FILE: [before, after]}, assets={}))
    print('staged', commit, flush=True)


def other_files(root):
    # Keep independent changes such as the public ID adapter on both trees.
    return {f.relative_to(root): sha(f) for tree in ('features', 'scripts', 'static')
            for f in (root / tree).rglob('*') if f.is_file() and '__pycache__' not in f.parts
            and str(f.relative_to(root)) not in (FILE, TEST)}


def switch(folder, rollback):
    info = json.loads((folder / 'manifest.json').read_text())
    assert run('git', '-C', deploy.SOURCE, 'rev-parse', 'HEAD') == info['commit']
    old, new = (Path(info[k]) for k in (('candidate', 'previous') if rollback else ('previous', 'candidate')))
    action = 'rollback' if rollback else 'apply'
    assert deploy.LINK.resolve() == old, 'later release present'
    assert [sha(Path(info[k]) / FILE) for k in ('previous', 'candidate')] == info['files'][FILE]
    assert other_files(old) == other_files(new), 'concurrent FB release change'
    before, after = (folder / (action + '-schedulers-' + k + '.json') for k in ('before', 'after'))
    run(sys.executable, deploy.HEALTH, 'snapshot', '--lane', 'fb', '--output', before)
    pid = run('systemctl', 'show', deploy.UNIT, '-p', 'MainPID', '--value')
    assert Path('/proc', pid, 'cwd').resolve() == old and deploy.LINK.resolve() == old
    deploy.point(deploy.LINK, new)
    try:
        deploy.restart_current_fb(folder, action)
    except Exception:
        if run('systemctl', 'show', deploy.UNIT, '-p', 'MainPID', '--value') == pid and deploy.LINK.resolve() == new:
            deploy.point(deploy.LINK, old)
        raise
    finally:
        run(sys.executable, deploy.HEALTH, 'restore', '--baseline', before, '--wait-seconds', '25',
            '--output', after, timeout=60)
    assert json.loads(after.read_text())['ok']
    assert json.loads(run('curl', '-fsS', '--retry', '12', '--retry-connrefused', '--retry-delay', '1',
                          '--max-time', '5', 'http://127.0.0.1:18835/health', timeout=90))['ok']
    new_pid = run('systemctl', 'show', deploy.UNIT, '-p', 'MainPID', '--value')
    assert deploy.LINK.resolve() == new and Path('/proc', new_pid, 'cwd').resolve() == new
    print(action, info['commit'], pid, new_pid, new, flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['stage', 'apply', 'rollback'])
    parser.add_argument('folder', type=Path)
    args = parser.parse_args()
    dest = args.folder.resolve()
    assert dest.is_relative_to('/mnt/data-disk') and run(
        'findmnt', '-rn', '-o', 'UUID', '--mountpoint', '/mnt/data-disk') == '3e8ac4e8-7770-456d-9e89-2ec5dd405fa8'
    if args.action == 'stage':
        stage(dest)
    else:
        switch(dest, args.action == 'rollback')
