"""Apply the verification diff to the live collector, preserving the public ID overlay."""
import os
from pathlib import Path
import shutil
import subprocess
import sys

BASE = Path(__file__).resolve().parents[3]
REPO = Path('/mnt/data-disk/social-analytics-warehouse/repo')
LINK = Path('/opt/social-analytics-warehouse/current')
MODULE = 'features/social_analytics/warehouse_refresh.py'
PREVIOUS = BASE / 'previous'
CANDIDATE = BASE / 'warehouse'
OLD = '4960dade55e5089e07503022bd209ae39605994f'
NEW = '6cb6d17cc9298ead7f19441181eadd729b3ed1d1'


def check(folder, expected):
    actual = subprocess.check_output(['git', 'hash-object', MODULE], cwd=folder, text=True).strip()
    if actual != expected:
        raise RuntimeError('Unexpected collector code in ' + str(folder))


def prepare():
    old = LINK.resolve(strict=True)
    check(old, OLD)
    PREVIOUS.write_text(str(old))
    shutil.copytree(old, CANDIDATE, symlinks=True, ignore=shutil.ignore_patterns('__pycache__'))
    patch = subprocess.check_output(['git', 'diff', BASE.name + '^', BASE.name, '--', MODULE], cwd=REPO)
    subprocess.run(['git', 'apply', '--whitespace=error'], cwd=CANDIDATE, input=patch, check=True)
    check(CANDIDATE, NEW)


def switch(rollback, dry):
    old = Path(PREVIOUS.read_text())
    if LINK.resolve(strict=True) != (CANDIDATE if rollback else old):
        raise RuntimeError('Collector pointer advanced')
    check(old, OLD)
    check(CANDIDATE, NEW)
    if not dry:
        temp = LINK.with_name('verify-' + str(os.getpid()))
        temp.symlink_to(old if rollback else CANDIDATE)
        os.replace(temp, LINK)
    print('checked' if dry else 'installed', LINK.resolve())


if __name__ == '__main__':
    action, = sys.argv[1:]
    if action == 'prepare':
        prepare()
    elif action in ('apply', 'check-rollback', 'rollback'):
        switch(action != 'apply', action == 'check-rollback')
    else:
        raise SystemExit('Use prepare | apply | check-rollback | rollback')
