"""Install the independent 913 timer and publish its aggregate in the FB card."""
from install import SRC,BASE,LIVE,BACK,UNITS,run,output,copy_file
from pathlib import Path
import sys,os,shutil,time
import grant_913 as g
import schedule_913 as s

NAME='comment-grant-913-slow'
SERVICE=NAME+'.service'
TIMER=NAME+'.timer'
FILES={SERVICE:(SRC/(SERVICE+'.in')).read_text().replace('@RELEASE@',str(SRC)).encode(),
       TIMER:(SRC/TIMER).read_bytes()}

def undo_timer():
    if (UNITS/TIMER).exists():
        g.require((UNITS/TIMER).read_bytes()==FILES[TIMER],'timer_changed')
        run('systemctl','disable','--now',TIMER)
    if (UNITS/SERVICE).exists():
        g.require((UNITS/SERVICE).read_bytes()==FILES[SERVICE],'service_changed')
        while output('systemctl','show',SERVICE,'--property=MainPID','--value')!='0':time.sleep(2)
    for f in FILES:
        if (UNITS/f).exists():(UNITS/f).unlink()
    run('systemctl','daemon-reload')

def restore_fb(backup):
    if LIVE.resolve()==SRC:
        run(sys.executable,'-B',SRC/'fb_upgrade.py','rollback',backup)

def install(prior):
    g.require(LIVE.resolve()==BASE/'releases'/prior and SRC==BASE/'releases'/SRC.name,'active_release')
    g.require(all(not (UNITS/k).exists() for k in FILES),'existing_unit')
    g.require(output("findmnt","-no","UUID","/mnt/data-disk")=="3e8ac4e8-7770-456d-9e89-2ec5dd405fa8",'data_disk')
    frozen=g.scope()
    initial=s.seed(frozen)
    g.require(initial['next']>g.ts()+300 and not s.STATE.exists(),'first_install_during_hold')
    dest=BACK/('schedule913-'+str(g.ts()))
    dest.mkdir(mode=0o700)
    shutil.copytree(g.ROOT,dest/'before')
    (dest/'release').write_text(SRC.name)
    (dest/'prior').write_text(prior)
    print('queue backup',dest,flush=True)
    backup=None
    try:
        for k,v in FILES.items():copy_file(UNITS/k,v)
        run('systemctl','daemon-reload')
        run('systemd-analyze','verify',UNITS/SERVICE,UNITS/TIMER)
        # The real first call is in the local-only cooldown. Confirm no grant attempts.
        run('systemctl','start',SERVICE)
        pub=g.read(s.PUBLIC)
        g.require(pub['phase']=='cooldown' and pub['next']==initial['next'] and pub['last']==0
                  and pub['counts']==s.count(initial) and not s.AUDIT.exists(),'initial_check')
        g.require(output('systemctl','show',SERVICE,'-p','Result','--value')=='success','initial_service')
        print('local initialization',pub,flush=True)
        run(sys.executable,'-B',SRC/'fb_upgrade.py','deploy',prior)
        backup=next(p for p in BACK.glob('fb-cycle-*') if (p/'new').is_file() and (p/'new').read_text()==SRC.name)
        (dest/'fb_backup').write_text(str(backup))
        for _ in range(35):
            v=g.read(BASE/'fb'/'summary.json')
            if v.get('grant913')==pub:break
            time.sleep(1)
        g.require(v.get('grant913')==pub,'summary')
        run('systemctl','enable','--now',TIMER)
        run('systemctl','is-active',TIMER)
        print('installed',dest,backup,flush=True)
    except Exception:
        undo_timer()
        if backup:restore_fb(backup)
        raise

def rollback(dest):
    g.require(dest.parent==BACK and (dest/'release').read_text()==SRC.name,'rollback_record')
    undo_timer()
    restore_fb(Path((dest/'fb_backup').read_text()))
    print("timer removed; current grants, receipts and schedule state retained")

if __name__=='__main__':
    os.umask(0o077)
    if sys.argv[1]=='deploy':install(sys.argv[2])
    elif sys.argv[1]=='rollback':rollback(Path(sys.argv[2]).resolve())
    else:raise ValueError('operation')
