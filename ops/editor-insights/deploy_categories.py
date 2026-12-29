"""Switch only the next hourly collector. Keep all web requests on their pinned data."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import re
import shutil

from deploy import BASE, SRC, BACKUP, REFRESH, TIMER, output, run, hash_of, replace, read, check

DROP=REFRESH.with_name(REFRESH.name+'.d')/'20-material-updates.conf'
NEW=SRC/'ops/editor-insights/snapshot.py'
OVERRIDE=f'[Service]\nExecStart=\nExecStart=/usr/bin/python3 -B -u {NEW}\n'.encode()


def active_script():
    cmd=output('systemctl','show',REFRESH.name,'-p','ExecStart','--value')
    found=re.search(r'argv\[\]=/usr/bin/python3 -B -u (/mnt/data-disk/editor-insights/releases/[a-f0-9]{40}/ops/editor-insights/snapshot.py) ',cmd)
    check(found,'unexpected collector command')
    return Path(found.group(1))


def verify(expected):
    check(active_script()==expected,'unexpected hourly executable')
    run('systemctl','is-active',TIMER.name)
    print('next refresh:',expected)


def apply():
    previous=active_script()
    check(previous!=NEW and previous.is_file() and NEW.is_file(),'release mismatch')
    check(not DROP.exists() and not DROP.is_symlink(),'existing collector override')
    verify(previous)
    BACKUP.mkdir(mode=0o700,exist_ok=False)
    for path in [REFRESH,BASE/'data/current.json',BASE/'data/status.json']:
        shutil.copy2(path,BACKUP/path.name)
    # Checkpoints are never edited in place. Preserve the previous files under
    # a private path; recovery must not rewind the report or group history.
    shutil.copytree(BASE/'staging/catalog/material',BACKUP/'material',copy_function=os.link)
    record=dict(version=SRC.name,old=str(previous),unit=hash_of(read(REFRESH)),
                path=str(DROP),override=hash_of(OVERRIDE))
    (BACKUP/'category-release.json').write_text(json.dumps(record,indent=2))
    DROP.parent.mkdir(mode=0o755,exist_ok=True)
    replace(DROP,OVERRIDE,None)
    run('systemctl','daemon-reload')
    verify(NEW)
    print('backup',BACKUP)


def rollback():
    record=json.loads((BACKUP/'category-release.json').read_text())
    check(hash_of(read(REFRESH))==record['unit'],'base unit changed')
    previous=Path(record['old'])
    check(previous.is_file(),'missing previous collector')
    if DROP.exists():
        check(active_script()==NEW,'collector changed')
        replace(DROP,None,record['override'])
    run('systemctl','daemon-reload')
    verify(previous)
    print('restored previous collector; kept current data and all permissions')


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('action',choices=['apply','verify','rollback'])
    args=parser.parse_args()
    check(SRC.parent==BASE/'releases' and re.fullmatch('[0-9a-f]{40}',SRC.name),'release directory')
    check(output('findmnt','-n','-o','UUID','/mnt/data-disk')=='3e8ac4e8-7770-456d-9e89-2ec5dd405fa8','data disk')
    if args.action=='verify':
        verify(NEW)
    else:
        with (BASE/'.deploy-lock').open('a') as deploy, (BASE/'staging/refresh.lock').open('a') as collector:
            fcntl.flock(deploy,fcntl.LOCK_EX|fcntl.LOCK_NB)
            fcntl.flock(collector,fcntl.LOCK_EX)
            (apply if args.action=='apply' else rollback)()
