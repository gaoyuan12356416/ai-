"""Deploy the X receipt-time correction in the existing reconciliation timer."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import py_compile
import shutil
import subprocess

CURRENT = Path('/opt/post-outcome-reconcile/current')
BASE = {'features/post_outcome_reconcile.py': '95265ff61abb9e5d64318f230461b62826bb5546cd7227e9d2708bd3eb3d641c',
        'scripts/post_outcome_reconcile.py': '2dcf266ea1a71c67aa35f733232c813aa58fc72c938c6dcfe12826c29855d645'}
FILES = [*BASE, 'features/reconciled_failure_time.py']


def digest(p): return hashlib.sha256(p.read_bytes()).hexdigest()
def run(*args): return subprocess.check_output(args, text=True).strip()


def switch(target):
    next_path = CURRENT.with_name('failure-time-next')
    next_path.symlink_to(target)
    os.replace(next_path, CURRENT)


def main():
    p = argparse.ArgumentParser()
    p.add_argument('action', choices=['prepare','activate','verify','rollback'])
    p.add_argument('--directory', type=Path, required=True)
    p.add_argument('--previous-deployment', type=Path)
    args = p.parse_args()
    directory = args.directory.resolve()
    directory.relative_to('/mnt/data-disk/x-failure-repair-20261208')
    manifest_file = directory / 'manifest.json'
    if args.action == 'prepare':
        source = Path(__file__).resolve().parents[1]
        assert not run('git','-C',str(source),'status','--porcelain','--untracked-files=no')
        previous = CURRENT.resolve(strict=True)
        expected = BASE
        if args.previous_deployment:
            args.previous_deployment.resolve().relative_to('/mnt/data-disk/x-failure-repair-20261208')
            prior = json.loads((args.previous_deployment / 'manifest.json').read_text())
            assert previous == Path(prior['candidate'])
            expected = prior['hashes']
        assert all(digest(previous / f) == h for f,h in expected.items()), 'reconcile_concurrent_changes'
        directory.mkdir(mode=0o700)
        candidate = directory / 'candidate'
        shutil.copytree(previous, candidate, symlinks=True)
        for f in FILES:
            shutil.copy2(source / f, candidate / f)
            py_compile.compile(str(candidate / f), doraise=True)
        m = dict(source=str(source), sha=run('git','-C',str(source),'rev-parse','HEAD'),
                 previous=str(previous), candidate=str(candidate),
                 hashes={f:digest(candidate / f) for f in FILES}, original_hashes=expected)
        manifest_file.write_text(json.dumps(m,indent=2))
        subprocess.run(['python3',str(candidate / 'scripts/post_outcome_reconcile.py'),
                        '--state',str(directory / 'preview.json'),'--limit','500'],check=True)
        preview = json.loads((directory / 'preview.json').read_text())
        assert not preview['x_failure_times'].get('error')
        print(json.dumps(dict(prepared=True,sha=m['sha'],time_corrections=len(preview['x_failure_times']['corrected']))))
        return
    m = json.loads(manifest_file.read_text())
    if args.action == 'activate':
        assert CURRENT.resolve() == Path(m['previous'])
        assert all(digest(CURRENT / f) == h for f,h in m.get('original_hashes', BASE).items())
        assert all(digest(Path(m['candidate']) / f) == h for f,h in m['hashes'].items())
        switch(m['candidate'])
        print('Switched reconciliation code; the existing timer will use it on its next invocation. No publisher restart.')
    elif args.action == 'rollback':
        assert CURRENT.resolve() == Path(m['candidate'])
        switch(m['previous'])
        print('Previous reconciliation code restored. Current business facts and audited timestamps retained.')
    else:
        assert CURRENT.resolve() == Path(m['candidate'])
        assert all(digest(CURRENT / f) == h for f,h in m['hashes'].items())
        assert run('systemctl','is-active','post-outcome-reconcile.timer') == 'active'
        latest = json.loads(Path('/mnt/data-disk/post-outcome-reconcile/latest.json').read_text())
        assert 'x_failure_times' in latest and not any(v.get('error') for v in latest.values())
        print(json.dumps(dict(verified=True,sha=m['sha'],latest_time_corrections=len(latest['x_failure_times']['corrected']))))


if __name__ == '__main__': main()
