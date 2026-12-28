"""Scoped compatibility for the first installed unit on systemd 239.

New installations have Type=simple in the base unit. The original deployment's
manifest stays valid while its activation is waiting for in-flight tasks.
"""
from argparse import ArgumentParser
import json
from pathlib import Path
import re
from deploy import ARCHIVE,BASE,SRC,BACKUP,run,read,check,hash_of,replace,output

DROP=ARCHIVE.with_name(ARCHIVE.name+'.d')/'10-editor-insights-239.conf'
DATA=b'[Service]\nType=simple\n'


def apply():
    old=read(ARCHIVE)
    check(old and b'Type=oneshot' in old and b'Restart=on-failure' in old,'unexpected base unit')
    expected=(Path(__file__).parent/ARCHIVE.name).read_text().replace('Type=simple','Type=oneshot')
    release=re.search(rb'/releases/([0-9a-f]{40})/ops/editor-insights/split.py',old).group(1).decode()
    check(old==expected.replace('@SOURCE@',str(BASE/'releases'/release)).encode(),'another change to archive service')
    check(not DROP.exists() and not DROP.is_symlink(),'override exists')
    BACKUP.mkdir(mode=0o700,parents=True,exist_ok=False)
    (BACKUP/'base-unit').write_bytes(old)
    (BACKUP/'compat.json').write_text(json.dumps(dict(parent=release,unit=hash_of(old),path=str(DROP),
                                                   before=None,after=hash_of(DATA)),indent=2))
    DROP.parent.mkdir(mode=0o755,exist_ok=True)
    replace(DROP,DATA,None)
    run('systemctl','daemon-reload')
    check(output('systemctl','show',ARCHIVE.name,'-p','Type','--value')=='simple','type')
    run('systemctl','enable',ARCHIVE.name)
    run('systemctl','start','--no-block',ARCHIVE.name)
    print('archive compatibility active',SRC.name,'backup',BACKUP)


def rollback():
    saved=json.loads((BACKUP/'compat.json').read_text())
    check(not ARCHIVE.exists() or hash_of(read(ARCHIVE))==saved['unit'],'base unit changed')
    if DROP.exists():
        replace(DROP,None,saved['after'])
    run('systemctl','daemon-reload')
    print('archive override removed, retained all data')


if __name__=='__main__':
    parser=ArgumentParser()
    parser.add_argument('action',choices=['apply','rollback'])
    check(SRC.parent==BASE/'releases' and re.fullmatch('[0-9a-f]{40}',SRC.name),'release')
    (apply if parser.parse_args().action=='apply' else rollback)()
