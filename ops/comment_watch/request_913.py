"""One user-requested same-writer, same-member, same-Page check. No timer import."""
import os,shutil
from contextlib import closing
import grant_913 as g, grant_rotation as r, schedule_913 as s
from engine import BASE,source

PAGE='1449123458287939'
AT=1797845671
ERROR='graph_400_368_1390008'

def eligible(state,p,a,before,prior):
    mark=g.read(s.MARKER)
    now=g.ts()
    g.require(not s.PAUSE.exists() and state['phase']=='cooldown' and state['mode']=='ai'
              and state['blocked_at']==mark['at']==AT and mark['reason']==ERROR
              and now>=AT+max(s.GAP,mark.get('after',0)) and now-state['last_write']>=s.GAP
              and now<min(1797955200,state['next']),'hold_changed')
    g.require(a=='913' and p==PAGE and prior and s.owner(prior)=='913' and prior['page']==p
              and prior['at']==1797845660 and prior['result']==ERROR and not prior['confirmed']
              and prior['before']==prior['observed']==before==[] and prior['desired']==['MODERATE']
              and not prior.get('revoked') and not prior.get('requested'),'changed_receipt')

def one():
    state=g.read(s.STATE)
    g.require(PAGE in r.validate_scope(state) and state['jobs'][PAGE]['status']=='ready','scope')
    eligible(state,PAGE,'913',[],s.previous(PAGE))
    disabled=set()
    gs={}
    try:
        live=s.inventory()[0]
        g.require(live.get(PAGE),'no_posts')
        gs=r.connect(disabled)
        g.require(r.candidate(state,gs,PAGE,disabled,s.previous(PAGE))[0]=='913','unavailable')
        with closing(source(BASE/'fb'/'events.sqlite3')) as d:
            g.require(s.kind_for(gs,PAGE,'owned_pages')=='owned_pages' and
                      g.pair(gs,PAGE)==gs['379'].tasks(PAGE)==[],'existing')
            def check(st,sessions,p,a,before,prior):
                eligible(st,p,a,before,prior)
                g.require(st==g.read(s.STATE) and prior==s.previous(p) and p in r.validate_scope(st)
                          and live[p]==s.inventory()[0].get(p) and sessions['379'].tasks(p)==before
                          and g.pair(sessions,p)==before and not s.PAUSE.exists(),'drift')
                b=BASE/'backup'/('requested-913-'+str(g.ts()))
                b.mkdir(mode=0o700)
                for f in (s.STATE,s.MARKER,s.PUBLIC,r.SCOPE,g.RECEIPTS/(p+'.json')):
                    shutil.copy2(f,b/f.name)
                print('backup',b,'writer 1 recipient 913',p,'receipts',len(live[p]),flush=True)
            g.require(s.process(state,gs,d,live,disabled,PAGE,True,requested_probe=check),'not_sent')
    except g.Failure as exc:
        if s.is_limit(str(exc)):s.stop_for(state,str(exc),getattr(exc,'retry_after',0))
        raise
    finally:
        for c in gs.values():c.c.close()
        if (s.previous(PAGE) or {}).get('requested'):s.save(state)
    print('result',s.previous(PAGE),'phase',state['phase'],'next',state['next'],s.count(state),flush=True)

if __name__=='__main__':
    import fcntl
    os.umask(0o077)
    with (g.ROOT/'schedule.lock').open('a') as handle:
        fcntl.flock(handle,fcntl.LOCK_EX|fcntl.LOCK_NB)
        with g.lock():one()
