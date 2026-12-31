"""Apply or revert just the two FB selector patches, preserving live receipts."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import time

HERE = Path(__file__).resolve().parent
SOURCE = HERE.parents[2]
TOOLS = Path('/mnt/data-disk/fb-revenue-readiness-20261208/source')
TOOL_VERSION = '90c7b8d4851eb8148ac92383d8ae58e33dc9c702'
# Incremental overlay on the verified FB material-pool release.
PATCHES = HERE / 'drama'
FILES = json.loads((PATCHES / 'files.json').read_text())


def git(folder, *args):
    return subprocess.check_output(['git', '-C', str(folder), *args], text=True).strip()


assert git(TOOLS, 'rev-parse', 'HEAD') == TOOL_VERSION
assert not git(TOOLS, 'status', '--porcelain', '--untracked-files=no', '--', 'scripts')
sys.path.insert(0, str(TOOLS))
from scripts.deploy_fb_revenue_readiness import restart_current_fb, LINK, UNIT, HEALTH, run, save, sha


def verify(root, index):
    for rel, pair in FILES.items():
        assert (root / rel).resolve().is_relative_to(root) and sha(root / rel) == pair[index], rel


def stage(folder):
    old = LINK.resolve(strict=True)
    verify(old, 0)
    folder.mkdir(mode=0o755)
    folder.chmod(0o755)
    new = folder / 'candidate'
    run('cp', '-a', '--reflink=auto', old, new, timeout=120)
    for rel in FILES:
        backup = folder / 'backup' / rel
        backup.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(old / rel, backup)
        run('git', '-C', new, 'apply', '--whitespace=error', PATCHES / (Path(rel).name + '.patch'))
        compile((new / rel).read_bytes(), rel, 'exec')
    verify(new, 1)
    verify(folder / 'backup', 0)
    run(sys.executable, '-B', HERE / 'check.py', new)
    save(folder / 'manifest.json', dict(commit=COMMIT, previous=str(old), candidate=str(new), files=FILES))
    print('prepared', COMMIT, new, flush=True)


def switch(folder, action):
    manifest = json.loads((folder / 'manifest.json').read_text())
    assert manifest['commit'] == COMMIT and manifest['files'] == FILES
    roots = [Path(manifest['previous']), Path(manifest['candidate'])]
    for i, root in enumerate(roots):
        verify(root, i)
    old, new = roots if action == 'apply' else roots[::-1]
    pid = run('systemctl', 'show', UNIT, '-p', 'MainPID', '--value')
    assert LINK.resolve() == Path('/proc', pid, 'cwd').resolve() == old
    before, after = (folder / (action + '-schedulers-' + when + '.json') for when in ('before', 'after'))
    run(sys.executable, HEALTH, 'snapshot', '--lane', 'fb', '--output', before)
    run(sys.executable, HEALTH, 'check', '--lane', 'fb', '--output', folder / (action + '-health-before.json'))
    # Avoid gating incoming connections during a long plan. The existing helper
    # gates only FB requests and confirms idle handler stacks before restart.
    deadline = time.monotonic() + 300
    while ('pid=' + pid + ',') in run('ss', '-Hntp'):
        if time.monotonic() >= deadline:
            raise RuntimeError('FB still handling requests, no switch performed')
        time.sleep(1)
    assert LINK.resolve() == old and run('systemctl', 'show', UNIT, '-p', 'MainPID', '--value') == pid
    temp = LINK.with_name('current.maiya-fb-' + COMMIT[:12])
    temp.symlink_to(new)
    temp.replace(LINK)
    try:
        restart_current_fb(folder, action)
    except Exception:
        if LINK.resolve() == new and run('systemctl', 'show', UNIT, '-p', 'MainPID', '--value') == pid:
            temp.symlink_to(old)
            temp.replace(LINK)
        raise
    finally:
        run(sys.executable, HEALTH, 'restore', '--baseline', before, '--wait-seconds', 25,
            '--output', after, timeout=65)
    assert json.loads(after.read_text())['ok']
    active = run('systemctl', 'show', UNIT, '-p', 'MainPID', '--value')
    assert active not in ('0', pid) and LINK.resolve() == Path('/proc', active, 'cwd').resolve() == new
    health = json.loads(run('curl', '-fsS', '--max-time', 4, '--retry', 8, '--retry-connrefused',
                            '--retry-delay', 1, 'http://127.0.0.1:18835/health'))
    assert health['ok']
    save(folder / (action + '-result.json'), dict(commit=COMMIT, prior_pid=pid, pid=active,
         path=str(new), health=health))
    print(action, pid, active, new, health, flush=True)


if __name__ == '__main__':
    action, destination = sys.argv[1:]
    folder = Path(destination).resolve()
    assert folder.is_relative_to('/mnt/data-disk') and action in ('stage', 'apply', 'rollback')
    COMMIT = git(SOURCE, 'rev-parse', 'HEAD')
    assert not git(SOURCE, 'status', '--porcelain', '--', str(HERE))
    if action == 'stage':
        stage(folder)
    else:
        switch(folder, action)
