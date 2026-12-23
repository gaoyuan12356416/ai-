"""Install the ad-only extension under the existing Page authorization timer lock."""
from contextlib import closing
import fcntl
import os
import shutil
import sqlite3
import sys
from pathlib import Path

import ads_grants as ads
import grant_913 as g
import grant_rotation as rot
import schedule_913 as s
from install_ads import ROOT,LIVE,SRC,HTML,APP,UNITS,copy_file,run,output
from install_913 import SERVICE,TIMER
from upgrade_ads import start,point,UNIT

OLD=ROOT/'releases'/'c1a8513ec9faf53918dc83c3fe08a3d59eaa95f9'
ORIGINAL=ROOT/'releases'/'3ba22988d6ca7ff1cb99c81039d15f2488c59b47'
WEB=[root/('fb-ad-comments.'+ext) for root in (HTML,APP/'static') for ext in ('html','js')]
FILE=UNITS/SERVICE


def definition(folder):
    return (folder/(SERVICE+'.in')).read_text().replace('@RELEASE@',str(folder)).encode()


def check(version,auth):
    g.require(LIVE.resolve()==version and FILE.read_bytes()==definition(auth),'release_changed')
    g.require(output('systemctl','show',SERVICE,'-p','MainPID','--value')=='0','batch_in_progress')
    g.require(all(p.read_bytes()==(version/p.name).read_bytes() for p in WEB),'static_changed')
    g.require(all((OLD/n).read_bytes()==(SRC/n).read_bytes() for n in
              ('ads_source.py','ads_web.py','facebook.py','engine.py','service.in','review.py')),'worker_scope')
    g.require(ads.LEDGER==ROOT/'fb-ads/fb/events.sqlite3','wrong_root')


def backup():
    path=ROOT/'backup'/('fb-ads-grants-'+str(g.ts()))
    path.mkdir(mode=0o700)
    print('backup',path,flush=True)
    (path/'version').write_text(SRC.name)
    shutil.copytree(g.ROOT,path/'grants')
    shutil.copy2(FILE,path/FILE.name)
    shutil.copy2(s.PUBLIC,path/s.PUBLIC.name)
    for p in WEB[:2]:shutil.copy2(p,path/p.name)
    with closing(engine_db()) as db,closing(sqlite3.connect(str(path/'ads.sqlite3'))) as dest:
        db.backup(dest)
        g.require(dest.execute('pragma quick_check').fetchone()[0]=='ok','backup_failed')
    return path


def engine_db():
    return sqlite3.connect('file:'+str(ads.LEDGER)+'?mode=ro',uri=True)


def configure(auth):
    copy_file(FILE,definition(auth))
    run('systemctl','daemon-reload')
    run('systemd-analyze','verify',FILE)
    g.require(output('systemctl','show',SERVICE,'-p','WorkingDirectory','--value')==str(auth),'wrong_auth_release')
    run('systemctl','is-active',TIMER)


def remove_extension(bak):
    # Never restore old receipts, counters, the write cursor, or a previous
    # restriction marker. Retain the removed jobs alongside the original backup.
    state=g.read(s.STATE)
    if 'ad_scope' not in state:return
    rot.validate_scope(state)
    meta=state.pop('ad_scope')
    jobs={p:state['jobs'].pop(p) for p in meta['extra']}
    g.atomic(bak/('ad-jobs-'+str(g.ts())+'.json'),dict(scope=meta,jobs=jobs))
    rot.validate_scope(state)
    s.save(state)
    s.log('removed_ad_jobs',count=len(jobs))
    with closing(sqlite3.connect('file:'+str(ads.LEDGER)+'?mode=rw',uri=True,timeout=8,isolation_level=None)) as db:
        db.execute("delete from health where name='grants'")


def rollback(bak,partial=False):
    g.require((bak/'version').read_text()==SRC.name,'incorrect_backup')
    if not partial:check(SRC,SRC)
    if LIVE.resolve()==SRC:run('systemctl','stop',UNIT)
    try:
        remove_extension(bak)
        if FILE.read_bytes()==definition(SRC):configure(ORIGINAL)
    finally:
        if LIVE.resolve()==SRC:point(OLD)
        for p in WEB:
            if p.read_bytes()==(SRC/p.name).read_bytes():copy_file(p,(OLD/p.name).read_bytes())
        if LIVE.resolve()==OLD:start(OLD)


def apply():
    check(OLD,ORIGINAL)
    current=g.read(s.STATE)
    g.require(current['phase']=='cooldown' and s.MARKER.exists() and current['next']>g.ts()
              and 'ad_scope' not in current,'unexpected_queue')
    marker=g.read(s.MARKER)
    disabled=set()
    clients=rot.connect(disabled)
    try:
        new=g.read(s.STATE)
        added,shared=ads.enroll(new,s.previous,lambda p:s.kind_for(clients,p,'owned_pages'))
    finally:
        for c in clients.values():c.c.close()
    g.require(all(new['jobs'][p]==j for p,j in current['jobs'].items()),'prior_jobs_changed')
    print('selection',added,shared,ads.status(new),flush=True)
    bak=backup()
    check(OLD,ORIGINAL)
    g.require(g.read(s.STATE)==current and g.read(s.MARKER)==marker,'grant_changed')
    try:
        configure(SRC)
        s.save(new)
        s.log('ad_enrollment',additional=added,overlap=shared,scope=new['ad_scope']['digest'])
        ads.report(new)
        run('systemctl','stop',UNIT)
        check(OLD,SRC)
        point(SRC)
        for p in WEB:copy_file(p,(SRC/p.name).read_bytes())
        start(SRC)
        check(SRC,SRC)
        rot.validate_scope(g.read(s.STATE))
        g.require(g.read(s.STATE)==new and g.read(s.MARKER)==marker,'state_changed')
        print('done',SRC.name,flush=True)
    except Exception:
        rollback(bak,partial=True)
        raise


if __name__=='__main__':
    os.umask(0o077)
    with (g.ROOT/'schedule.lock').open('a') as f:
        fcntl.flock(f,fcntl.LOCK_NB|fcntl.LOCK_EX)
        if sys.argv[1:]==['apply']:apply()
        elif len(sys.argv)==3 and sys.argv[1]=='rollback':rollback(Path(sys.argv[2]))
        else:raise ValueError('apply or rollback BACKUP')
