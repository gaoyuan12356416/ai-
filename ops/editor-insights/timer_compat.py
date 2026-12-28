"""Remove the initial trigger of the already-installed timer without touching its manifest."""
import argparse
import json
from pathlib import Path
import re
from deploy import TIMER,BASE,SRC,BACKUP,run,read,check,hash_of,replace,output

DROP=TIMER.with_name(TIMER.name+'.d')/'10-calendar-only.conf'
DATA=b'[Timer]\nOnActiveSec=\nOnCalendar=*-*-* *:05:00 Asia/Shanghai\n'


def apply():
    expected=Path(__file__).with_name(TIMER.name).read_bytes().replace(b'[Timer]\n',b'[Timer]\nOnActiveSec=25s\n')
    check(read(TIMER)==expected and not DROP.exists() and not DROP.is_symlink(),'timer has changed')
    BACKUP.mkdir(mode=0o700,parents=True,exist_ok=False)
    (BACKUP/'base-timer').write_bytes(expected)
    (BACKUP/'timer.json').write_text(json.dumps(dict(timer=hash_of(expected),path=str(DROP),
                                                   before=None,after=hash_of(DATA)),indent=2))
    DROP.parent.mkdir(mode=0o755,exist_ok=True)
    replace(DROP,DATA,None)
    run('systemctl','daemon-reload')
    check(not output('systemctl','show',TIMER.name,'-p','TimersMonotonic','--value'),'unexpected interval')
    check('*:05:00' in output('systemctl','show',TIMER.name,'-p','TimersCalendar','--value'),'calendar')
    run('systemctl','is-active',TIMER.name)
    print('calendar only',SRC.name,'backup',BACKUP)


def rollback():
    saved=json.loads((BACKUP/'timer.json').read_text())
    check(not TIMER.exists() or hash_of(read(TIMER))==saved['timer'],'base timer changed')
    if DROP.exists():
        replace(DROP,None,saved['after'])
    run('systemctl','daemon-reload')


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('action',choices=['apply','rollback'])
    check(SRC.parent==BASE/'releases' and re.fullmatch('[0-9a-f]{40}',SRC.name),'release')
    (apply if parser.parse_args().action=='apply' else rollback)()
