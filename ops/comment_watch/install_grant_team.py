"""Enable the three verified recipients in the existing low-frequency scheduler."""
from pathlib import Path
import os
import shutil
import sys

import ads_grants as ads
import grant_913 as g
import grant_rotation as rot
import grant_team as team
import schedule_913 as q
from install import SRC,HTML,APP,UNITS,copy_file,output,run
from install_913 import SERVICE,TIMER

OLD=g.BASE/'releases'/'6e045ccc6b83f988ff7924dd7ea9becbb63567d3'
WEB=[root/('fb-ad-comments.'+x) for root in (HTML,APP/'static') for x in ('html','js')]
UNIT=UNITS/SERVICE
DENIED='1293115223896261'
TRIAL='1382273124976726'
AT=1798018612
ARCHIVE=g.ROOT/('restriction-member-1-'+str(AT)+'.json')


def unit(version):
    return (version/(SERVICE+'.in')).read_text().replace('@RELEASE@',str(version)).encode()


def check(version):
    g.require(q.BASE==g.BASE and SRC==g.BASE/'releases'/SRC.name and
              output('systemctl','show',SERVICE,'-p','MainPID','--value')=='0','in_flight')
    g.require(UNIT.read_bytes()==unit(version) and
              all(p.read_bytes()==(version/p.name).read_bytes() for p in WEB),'version_changed')


def prepare(state):
    rot.validate_scope(state)
    g.require('team' not in state and not q.PAUSE.exists() and state['phase']=='cooldown'
              and state['mode']=='ai' and state['blocked_at']==AT and q.MARKER.is_file(),'queue_drift')
    mark=g.read(q.MARKER)
    reject=q.previous(DENIED)
    pilot=q.previous(TRIAL)
    g.require(mark['at']==AT and mark['reason']=='graph_400_368_1390008' and
              q.owner(reject)==reject['writer']=='1' and reject['result']==mark['reason'] and
              not reject.get('retry_after') and state['jobs'][DENIED]['status']=='ready' and
              state['jobs'][DENIED]['operator']=='1','restriction_changed')
    # A different, fresh Page was independently granted and read after the refusal.
    # Retain the original deadline and binding of both the refused account and Page.
    g.require(q.verified(pilot) and q.owner(pilot)=='913' and pilot['writer']=='248'
              and pilot['result']=='accepted' and pilot['at']==state['last_write']>AT
              and pilot['probe']['scope']=='fb_ads' and state['jobs'][TRIAL]['status']=='granted',
              'no_verified_independent_read')
    state.update(team=list(team.MEMBERS),team_intro=True,cursor=team.MEMBERS.index('248'),
                 holds={'1':dict(mark,page=DENIED,next=state['next'])},
                 phase='active',reason='',next=max(g.ts(),state['last_write']+q.GAP+1))
    return state


def preview():
    state=prepare(g.read(q.STATE))
    disabled=set()
    gs=team.connect(disabled,set())
    try:
        print('verified',sorted(gs.actors),sorted(gs.writers),'readers',gs.readers,'errors',gs.errors,flush=True)
        g.require('248' in gs.writers and '913' in gs.actors,'changed_roles')
        g.require('MODERATE' in g.pair(gs,TRIAL,team.TARGETS['913'].member),'pilot_lost')
        ads.comments(gs[team.TARGETS['913'].info],TRIAL,ads.posts(TRIAL))
        print('scope',len(state['jobs']),state['holds'],flush=True)
        for p,write in q.order(state,g.ts()):
            if not write:continue
            a,cursor,issuer=team.select(state,gs,p,disabled,q.previous(p))
            print('preview',p,a,issuer,q.kind_for(gs,p,state['jobs'][p]['kind']),
                  ads.missing(p),flush=True)
            state['cursor']=cursor
    finally:
        for t in gs.values():t.c.close()


def switch(version):
    copy_file(UNIT,unit(version))
    run('systemctl','daemon-reload')
    run('systemd-analyze','verify',UNIT)
    g.require(output('systemctl','show',SERVICE,'-p','WorkingDirectory','--value')==str(version),
              'wrong_working_directory')
    run('systemctl','is-active',TIMER)
    for p in WEB:
        g.require(p.read_bytes() in ((OLD/p.name).read_bytes(),(SRC/p.name).read_bytes()),'later_edit')
        copy_file(p,(version/p.name).read_bytes())


def activate():
    check(OLD)
    original=g.read(q.STATE)
    snap=g.read(rot.SCOPE)
    state=prepare(g.read(q.STATE))
    g.require(not ARCHIVE.exists() and list(rot.ROTATION)==snap['rotation'],'already_installed')
    bak=g.BASE/'backup'/('fb-team-'+str(g.ts()))
    bak.mkdir(mode=0o700)
    (bak/'version').write_text(SRC.name)
    shutil.copytree(g.ROOT,bak/'grants')
    for p in [UNIT,q.PUBLIC,*WEB[:2]]:shutil.copy2(p,bak/p.name)
    print('backup',bak,flush=True)
    check(OLD)
    g.require(g.read(q.STATE)==original and g.read(rot.SCOPE)==snap and
              g.read(q.MARKER)==g.read(bak/'grants'/q.MARKER.name) and not q.PAUSE.exists(),'concurrent_change')
    try:
        switch(SRC)
        os.replace(q.MARKER,ARCHIVE)
        g.atomic(rot.SCOPE,dict(snap,rotation=list(team.MEMBERS)))
        rot.validate_scope(state)
        q.save(state)
        ads.report(state)
        g.require(g.read(q.STATE)['jobs']==original['jobs'] and
                  g.read(rot.SCOPE)['pages']==snap['pages'],'job_changed')
        q.log('enable_three_members',operators=list(team.MEMBERS),hold=state['holds'],
              evidence=TRIAL,scope=state['scope'])
        print('enabled',team.summary(state),flush=True)
    except Exception:
        # The exclusive scheduler lock is held throughout setup. No Page calls are made here.
        if ARCHIVE.exists() and not q.MARKER.exists():os.replace(ARCHIVE,q.MARKER)
        g.atomic(rot.SCOPE,snap)
        q.save(original)
        switch(OLD)
        ads.report(original)
        raise


def rollback(bak):
    check(SRC)
    g.require((bak/'version').read_text()==SRC.name,'wrong_backup')
    state=g.read(q.STATE)
    rot.validate_scope(state)
    snap=g.read(rot.SCOPE)
    g.atomic(bak/('before-rollback-'+str(g.ts())+'.json'),state)
    if '1' in state.get('holds',{}) and not q.MARKER.exists():
        hold=state['holds']['1']
        mark=g.read(ARCHIVE)
        g.require(mark['at']==hold['at'],'hold_changed')
        g.atomic(q.MARKER,mark)
        state.update(phase='cooldown',reason=hold['reason'],blocked_at=mark['at'],
                     next=max(hold['next'],state['next']),completed_probe=min(state['completed_probe'],mark['at']-1))
    for k in ('team','holds','team_intro'):state.pop(k,None)
    state['cursor']%=len(rot.ROTATION)
    # Return only the roster to the old reader. Preserve every current job, stamp
    # and receipt, including subsequent restrictions and grants to 913.
    g.atomic(rot.SCOPE,dict(snap,rotation=list(rot.ROTATION)))
    rot.validate_scope(state)
    q.save(state)
    ads.report(state)
    switch(OLD)
    q.log('team_rollback',scope=state['scope'])


if __name__=='__main__':
    import fcntl
    os.umask(0o077)
    if sys.argv[1:]==['preview']:preview()
    else:
        with (g.ROOT/'schedule.lock').open('a') as lock:
            fcntl.flock(lock,fcntl.LOCK_NB|fcntl.LOCK_EX)
            if sys.argv[1:]==['activate']:activate()
            elif len(sys.argv)==3 and sys.argv[1]=='rollback':rollback(Path(sys.argv[2]))
            else:raise ValueError('preview, activate, rollback BACKUP')
