"""Apply or revert the FB ad worker and its scope notice. No change to live ledgers."""
import os
import sqlite3
import sys
import time
from contextlib import closing
from pathlib import Path
from install_ads import SRC, ROOT, DATA, LIVE, HTML, APP, SERVICES, copy_file, run, output

PREVIOUS=ROOT/'releases'/'1bd55a1559ee4991eb42981588ce67a2147035f7'
UNIT=SERVICES[2]
NOTICE='fb-ad-comments.html'
TARGETS=[HTML/NOTICE,APP/'static'/NOTICE]


def check(version):
    if not LIVE.is_symlink() or LIVE.resolve()!=version:
        raise RuntimeError('active deployment changed')
    for p in TARGETS:
        if p.read_bytes()!=(version/NOTICE).read_bytes():
            raise RuntimeError('later change: '+str(p))
    for name in ('ads_source.py','ads_web.py','engine.py','review.py','facebook.py','service.in'):
        if (SRC/name).read_bytes()!=(PREVIOUS/name).read_bytes():
            raise RuntimeError('not a worker-only upgrade: '+name)


def save():
    check(PREVIOUS)
    bak=ROOT/'backup'/('fb-ads-schedule-'+str(int(time.time())))
    bak.mkdir(mode=0o700)
    (bak/'version').write_text(SRC.name)
    (bak/'previous').write_text(PREVIOUS.name)
    (bak/NOTICE).write_bytes(TARGETS[0].read_bytes())
    with closing(sqlite3.connect('file:'+str(DATA/'fb/events.sqlite3')+'?mode=ro',uri=True)) as db,closing(sqlite3.connect(str(bak/'ads.sqlite3'))) as backup:
        db.backup(backup)
        if backup.execute('pragma quick_check').fetchone()[0]!='ok':
            raise RuntimeError('backup check failed')
    print('backup',bak,flush=True)
    return bak


def point(version):
    tmp=LIVE.with_name('next-'+str(os.getpid()))
    tmp.symlink_to(version)
    os.replace(tmp,LIVE)


def start(version):
    run('systemctl','start',UNIT)
    time.sleep(3)
    run('systemctl','is-active',UNIT)
    pid=output('systemctl','show',UNIT,'-p','MainPID','--value')
    if Path('/proc',pid,'cwd').resolve()!=version:
        raise RuntimeError('incorrect version')
    print('running',version,pid,flush=True)


def switch(old,new,bak):
    if (bak/'version').read_text()!=SRC.name or (bak/'previous').read_text()!=PREVIOUS.name:
        raise RuntimeError('backup mismatch')
    check(old)
    run('systemctl','stop',UNIT)  # SIGTERM drains both pools and current reviews.
    try:
        check(old)
        point(new)
        for p in TARGETS:
            if p.read_bytes()!=(old/NOTICE).read_bytes():raise RuntimeError('concurrent change')
            copy_file(p,(new/NOTICE).read_bytes())
        start(new)
    except Exception:
        if LIVE.resolve()==new:
            run('systemctl','stop',UNIT)
            point(old)
            for p in TARGETS:
                if p.read_bytes()==(new/NOTICE).read_bytes():copy_file(p,(old/NOTICE).read_bytes())
        if LIVE.resolve()==old:start(old)
        raise


if __name__=='__main__':
    if sys.argv[1:]==['apply']:switch(PREVIOUS,SRC,save())
    elif len(sys.argv)==3 and sys.argv[1]=='rollback':switch(SRC,PREVIOUS,Path(sys.argv[2]))
    else:raise ValueError('apply or rollback BACKUP')
