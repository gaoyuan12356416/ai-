"""Switch only the one-shot Page grant service and its two status widgets."""
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import sys

from install import SRC, HTML, APP, UNITS, copy_file, output, run
from install_913 import SERVICE,TIMER
import ads_grants as ads
import grant_913 as g
import grant_rotation as rot
import grant_writers as writers
import schedule_913 as q

OLD=g.BASE/'releases'/'db8e7d6a0df57a919b36f05385d8b68e19f29803'
STATIC=g.BASE/'releases'/'8bc3a3fcf3a66cc052616ccf2c18a6bcf5911c46'
TAG='admin-assignment-20261224'
UNIT=UNITS/SERVICE
WEB=[root/(stem+ext) for root in (HTML,APP/'static')
     for stem in ('comment-watch','fb-ad-comments') for ext in ('.js','.html')]


def unit(src):
    return (src/(SERVICE+'.in')).read_text().replace('@RELEASE@',str(src)).encode()


def check(src):
    g.require(output('systemctl','show',SERVICE,'-p','MainPID','--value')=='0'
              and output('systemctl','show',SERVICE,'-p','WorkingDirectory','--value')==str(src)
              and UNIT.read_bytes()==unit(src),'active_or_changed')
    g.require(not q.PAUSE.exists(),'paused')


def prepare(s):
    rot.validate_scope(s)
    mark=g.read(q.MARKER)
    g.require(s.get('team')==list(q.team.MEMBERS) and 'issuers' not in s and
              s['phase']=='cooldown' and mark['at']==s['blocked_at']==1798040182 and
              mark['reason']==s['reason']=='graph_400_368_1390008','schedule_changed')
    held=s.pop('holds')
    held['248']=dict(mark,page='1331907856674994',next=s['next'])
    g.require(set(held)=={'1','248'},'changed_prior_writers')
    for a,h in held.items():
        p=h['page']
        r=q.previous(p)
        g.require(r['writer']==a==q.owner(r) and r['result']==h['reason'] and
                  s['jobs'][p]['status']=='ready','unexpected_prior_receipt')
        # Old self-assignment requests stay read-only. These identities now
        # receive other Pages but are never used as issuing administrators.
        s['jobs'][p].update(status='review',due=h['next'])
    verified=[]
    for actor,writer in [('913','241'),('1','296'),('248','343')]:
        p=s[TAG][actor]
        r=q.previous(p)
        g.require(q.verified(r) and r['writer']==writer and q.owner(r)==actor and
                  r['at']>mark['at'] and r['result']=='accepted' and s['jobs'][p]['status']=='granted',
                  'missing_independent_grant')
        s['jobs'][p]['writer']=writer
        verified.append(r['at'])
    times=[e['time'] for line in q.AUDIT.read_text().splitlines()
           if (e:=json.loads(line))['event']=='intent'][-q.LIMIT:]
    g.require(times[-3:]==verified and times[-1]==s['last_write'],'recent_writes_changed')
    s.update(issuers=list(writers.ORDER),writer_cursor=3,cursor=0,write_times=times,
             writer_holds={},writer_errors={},former_writers=held,phase='active',reason='',
             next=max(g.ts(),s['last_write']+q.GAP+1))
    return s


def preview():
    check(OLD)
    s=prepare(g.read(q.STATE))
    batch=q.order(s,g.ts())
    reviewers={q.owner(r) for p,write in batch if not write and (r:=q.previous(p))}
    disabled=set()
    gs=writers.connect(s,disabled,reviewers)
    try:
        print('admins',sorted(gs.writers),'readers',sorted(gs.actors),'admin_errors',s['writer_errors'],
              'recipient_errors',gs.errors,'remaining_budget',writers.budget(s,g.ts()),flush=True)
        g.require(gs.writers and gs.actors and len(gs.graphs)>=2,'no_active_pair')
        slots=writers.budget(s,g.ts())
        for p,write in batch:
            if slots<=0:break
            if not write:continue
            receipt=q.previous(p)
            if not writers.bind(s,gs,p,disabled,receipt,True):continue
            kind=q.kind_for(gs,p,s['jobs'][p]['kind'])
            if not kind:
                print('outside',p,flush=True)
                continue
            a,cursor,who=q.team.select(s,gs,p,disabled,receipt)
            if not a:continue
            before=g.pair(gs,p,q.TARGETS[a].member)
            print('preview',p,who,a,kind,before,flush=True)
            if who:
                s['writer_cursor']=(writers.ORDER.index(who)+1)%len(writers.ORDER)
                slots-=1
            s['cursor']=cursor
    finally:
        for token in gs.values():token.c.close()


def new_body(path,body):
    if path.suffix=='.js':
        g.require(body==(STATIC/path.name).read_bytes(),'static_changed')
        return (SRC/path.name).read_bytes()
    old=rb'(/'+re.escape(path.stem.encode())+rb'\.js\?v=)[a-zA-Z0-9_.-]+'
    changed,n=re.subn(old,lambda m:m[1]+SRC.name[:12].encode(),body)
    g.require(n==1,'cache_reference_changed')
    return changed


def update_unit(src):
    copy_file(UNIT,unit(src))
    run('systemctl','daemon-reload')
    check(src)
    run('systemctl','is-active',TIMER)


def activate():
    check(OLD)
    original=g.read(q.STATE)
    s=prepare(g.read(q.STATE))
    backup=g.BASE/'backup'/('seven-admin-'+str(g.ts()))
    backup.mkdir(mode=0o700)
    print('backup',backup,flush=True)
    shutil.copytree(g.ROOT,backup/'queue')
    shutil.copy2(UNIT,backup/UNIT.name)
    shutil.copy2(q.PUBLIC,backup/q.PUBLIC.name)
    (backup/'version').write_text(SRC.name)
    for i,p in enumerate(WEB):
        body=p.read_bytes()
        (backup/str(i)).write_bytes(body)
        new_body(p,body)
    archive=g.ROOT/('restriction-writer-248-'+str(original['blocked_at'])+'.json')
    check(OLD)
    g.require(original==g.read(q.STATE) and not archive.exists() and
              g.read(q.MARKER)==g.read(backup/'queue'/q.MARKER.name),'concurrent_change')
    changed=[]
    try:
        update_unit(SRC)
        for i,p in enumerate(WEB):
            old=(backup/str(i)).read_bytes()
            g.require(p.read_bytes()==old,'static_changed_during_install')
            copy_file(p,new_body(p,old))
            changed.append((p,old))
        os.replace(q.MARKER,archive)
        q.save(s)
        g.require(rot.validate_scope(s)==rot.validate_scope(original) and
                  all(p.read_bytes()==(backup/'queue'/'receipts'/p.name).read_bytes()
                      for p in g.RECEIPTS.glob('*.json')),'receipts_changed')
        q.log('activate_writers',admins=s['issuers'],former=s['former_writers'],verified=s[TAG])
    except Exception:
        if archive.exists() and not q.MARKER.exists():os.replace(archive,q.MARKER)
        q.save(original)
        for p,body in changed:copy_file(p,body)
        update_unit(OLD)
        raise
    for page in s[TAG].values():ads.queue_rescan(page,q.log)
    try:ads.report(s)
    except Exception as exc:q.log('ad_report_error',reason=type(exc).__name__)
    print('active',json.dumps(g.read(q.PUBLIC)),flush=True)


def rollback(backup):
    check(SRC)
    g.require((backup/'version').read_text()==SRC.name,'wrong_backup')
    s=g.read(q.STATE)
    rot.validate_scope(s)
    g.require(s.get('issuers')==list(writers.ORDER),'changed_roster')
    shutil.copytree(g.ROOT,backup/('before-rollback-'+str(g.ts())))
    former=s['former_writers']
    s['holds']={'1':former['1']}
    for a,h in former.items():
        p=h['page']
        r=q.previous(p)
        if r and r.get('result')==h['reason'] and not r.get('confirmed') and not r.get('revoked'):
            s['jobs'][p].update(status='ready',due=h['next'],error=h['reason'])
    if not q.MARKER.exists():
        g.atomic(q.MARKER,g.read(backup/'queue'/q.MARKER.name))
    mark=g.read(q.MARKER)
    s.update(phase='cooldown',blocked_at=mark['at'],reason=mark['reason'],
             next=max(s['next'],former['248']['next'],q.slot(mark['at']+mark['after'])),
             completed_probe=min(s['completed_probe'],mark['at']-1))
    for key in ('issuers','former_writers','writer_cursor','write_times','writer_holds','writer_errors'):
        s.pop(key,None)
    q.save(s)
    update_unit(OLD)
    for i,p in enumerate(WEB):
        original=(backup/str(i)).read_bytes()
        if p.read_bytes()==new_body(p,original):copy_file(p,original)
    q.log('rollback_writers',backup=backup.name)
    ads.report(s)


if __name__=='__main__':
    os.umask(0o077)
    if sys.argv[1:] == ['preview']:preview()
    else:
        with (g.ROOT/'schedule.lock').open('a') as fp:
            fcntl.flock(fp,fcntl.LOCK_NB|fcntl.LOCK_EX)
            if sys.argv[1:]==['activate']:activate()
            elif len(sys.argv)==3 and sys.argv[1]=='rollback':rollback(Path(sys.argv[2]))
            else:raise SystemExit('expected preview, activate or rollback')
