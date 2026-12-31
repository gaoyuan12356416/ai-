"""One shared low-frequency Page grant queue, including the original 913 receipts."""
import json,os,sys,time
from collections import Counter
from contextlib import closing

import grant_913 as g
import grant_rotation as rotation
import grant_team as team
import grant_writers as writers
import ads_grants as ads
from fb_targets import TARGETS,owner
from engine import atomic,source,BASE
from facebook import inventory

STATE=g.ROOT/'schedule.json'
PUBLIC=BASE/'fb'/'grant913.json'
MARKER=g.ROOT/'restriction.json'
AUDIT=g.ROOT/'schedule.jsonl'
PAUSE=g.ROOT/'pause'
PLAN=g.ROOT/'plan.json'
DAY=86400
LIMIT=10
GAP=60
INTERVAL=1800
REVIEW_DELAY=6*3600
COLD=2*DAY

def slot(t):
    # Asia/Shanghai calendar minutes 05 and 35.
    return ((int(t)-300+INTERVAL-1)//INTERVAL)*INTERVAL+300

def log(event,**data):
    with AUDIT.open('a') as f:
        f.write(json.dumps(dict(event=event,time=g.ts(),**data),separators=(',',':'))+'\n')
        f.flush()
        os.fsync(f.fileno())

def is_limit(reason):
    a=reason.split('_')
    return len(a)>2 and a[0]=='graph' and (a[1]=='429' or a[2] in ('368','4','32','17','613','80001'))

def app_probe(s):
    return s['phase']=='cooldown' and writers.shared(s.get('reason',''))

def restriction_delay(reason,delay=0):
    return max(INTERVAL if writers.shared(reason) else COLD,delay)

def restriction_due(mark):
    due=mark['at']+restriction_delay(mark['reason'],mark.get('after',0))
    return due if writers.shared(mark['reason']) else slot(due)

def wait_for_app_probe():
    # A refusal at :05:24 is due at :35:24, just after the :35 timer.
    # Wait without either lock. tick() rereads the queue and all gates afterwards.
    if PAUSE.exists() or not MARKER.exists() or not STATE.exists():return
    s=g.read(STATE)
    if app_probe(s):
        delay=s['next']-g.ts()
        if 0<delay<INTERVAL:time.sleep(delay)

def retryable(result):
    # Only a definite refusal or proof the previous request was never sent.
    return result=='not_submitted' or (is_limit(result) and result.startswith(('graph_400_', 'graph_403_', 'graph_429_')))

def verified(r):
    return bool(r and r.get('confirmed') and 'MODERATE' in r.get('observed',[])
                and r.get('probe',{}).get('read_ok') and not r.get('revoked'))

def previous(page):
    f=g.RECEIPTS/(page+'.json')
    if not f.exists():return None
    r=g.read(f)
    g.require(r['page']==page and owner(r),'bad_receipt')
    return r

def seed(allowed):
    plan=g.read(PLAN)
    kinds=plan['assets']
    g.require(plan['system_user']==g.USER and plan['business']==g.BM and set(kinds)|set(plan['outside'])==allowed
              and not set(kinds).intersection(plan['outside']),'plan_changed')
    mark=g.read(MARKER)
    g.require(is_limit(mark['reason']),'unknown_restriction')
    state=dict(scope=g.SNAPSHOT,phase='cooldown',next=restriction_due(mark),last_write=0,
               blocked_at=mark['at'],reason=mark['reason'],completed_probe=0,rounds=0,jobs={})
    for p in sorted(allowed):
        kind=kinds.get(p,'')
        r=previous(p)
        status='ready' if kind else 'outside'
        if verified(r):status='granted'
        elif r and r.get('revoked'):status='revoked'
        elif r and not retryable(r.get('result','')):status='pending'
        priority=0 if r and retryable(r.get('result','')) else 1
        state['jobs'][p]=dict(kind=kind,status=status,due=0,priority=priority)
    return state

def update(job,status,delay=0,error=''):
    job.update(status=status,due=g.ts()+delay,error=error)

def count(state):
    return dict(Counter(x['status'] for x in state['jobs'].values()))

def save(state):
    atomic(STATE,state)
    phase=state['phase']
    if phase=='active' and not any(x['status'] in ('ready','retry','pending','review') for x in state['jobs'].values()):
        phase='assets' if count(state).get('outside') else 'complete'
    atomic(PUBLIC,dict(phase=phase,next=state['next'],reason=state.get('reason',''),
                       checked_at=g.ts(),counts=count(state),last=state['last_write'],
                       total=len(state['jobs']),gap=GAP,limit=LIMIT,interval=INTERVAL,
                       **(rotation.summary(state) if state.get("mode")=="ai" else {})))

def stop_for(s,reason,delay=0):
    now=g.ts()
    mark=dict(at=now,reason=reason,after=restriction_delay(reason,delay))
    atomic(MARKER,mark)
    s.update(phase='cooldown',blocked_at=now,next=restriction_due(mark),reason=reason)
    log('restricted',**mark)
    save(s)

def gates(s):
    if PAUSE.exists():return 'paused'
    if MARKER.exists():
        m=g.read(MARKER)
        if not is_limit(m['reason']):return 'paused'
        if m['at']>s['completed_probe']:
            s['phase']='cooldown'
            s['blocked_at']=m['at']
            s['reason']=m['reason']
            s['next']=max(s['next'],restriction_due(m))
    return s['phase']

def kind_for(gs,p,preferred):
    kinds=['owned_pages','client_pages']
    if preferred=='client_pages':kinds.reverse()
    for kind in kinds:
        if gs[getattr(gs,'readers',('1',))[0]].pages(g.BM+'/'+kind,p):return kind
    return ''

def publish(p,r,job):
    atomic(g.RECEIPTS/(p+'.json'),r)
    if verified(r):
        update(job,'granted')
        log('read_verified',page=p,posts=r['probe']['posts'],comments=r['probe']['comments'])
    else:update(job,'pending',REVIEW_DELAY,'readback_pending')

def check_result(gs,p,r,job,ids=None,ad=False):
    # No assignment is retried here, even if the process crashed after creating the intent.
    actor=owner(r)
    g.require(actor,'bad_receipt')
    target=TARGETS[actor]
    tasks=g.pair(gs,p,target.member) if ids else g.pair(gs,p)
    r.update(observed=tasks,confirmed=set(r['desired'])<=set(tasks),verified_at=g.ts())
    r.pop('probe',None)
    publish(p,r,job)
    if r['confirmed']:
        if ids and not gs.covers(actor,p):
            r['probe']=dict(read_ok=False,error='page_not_selected')
            publish(p,r,job)
            job['error']='page_not_selected'
            return False
        if ad:r['probe']=ads.comments(gs[target.info],p,ids)
        else:r['probe']=g.comments(gs[target.info],p,ids) if ids else g.comments(gs['379'],p)
        publish(p,r,job)
    return verified(r)

def release(s,p):
    now=g.ts()
    if app_probe(s):s['next']=slot(now+1)
    s.update(phase='active',reason='',completed_probe=now)
    log('probe_verified',page=p)
    save(s)
    # The previous restriction remains in the audit. Never clear it based on elapsed time.
    if MARKER.exists():
        mark=g.read(MARKER)
        if mark['at']==s['blocked_at']:
            os.replace(MARKER,g.ROOT/('restriction-'+str(mark['at'])+'.json'))

def process(s,gs,d,live,disabled,p,can_write):
    """Return true only if an actual assignment request was sent."""
    job=s['jobs'][p]
    rotating=s.get('mode')=='ai'
    ad=rotating and ads.added(s,p)
    ids=(ads.posts(p) if ad else live.get(p)) if rotating else None
    r=previous(p)
    if verified(r):
        update(job,'granted')
        if s.get('team'):team.confirmed(s,p,r)
        return False
    if ad and not ids:
        update(job,'pending' if r and not retryable(r.get('result','')) else 'retry',REVIEW_DELAY,'no_active_ad_story')
        return False
    if (r and r.get('revoked')) or p in disabled or (not ad and p not in live) or (rotating and not ids):
        update(job,'revoked')
        return False
    pooled=bool(s.get('issuers'))
    read_only=r and ((not retryable(r.get('result','')) and not (s.get('team') and r.get('access_refused')))
                     or (pooled and r.get('writer') in s['former_writers']))
    if pooled and not writers.bind(s,gs,p,disabled,r,can_write and not read_only):
        held=s['writer_holds'].get((r or {}).get('writer'),{})
        update(job,'retry',max(INTERVAL,held.get('next',0)-g.ts()),'writer_unavailable')
        return False
    if read_only:
        # Unknown, accepted or partially verified: reconcile using the original receipt only.
        update(job,'pending',REVIEW_DELAY)
        if rotating:g.require(owner(r) in gs.actors and (TARGETS[owner(r)].graph,p) not in disabled,'verify_recipient')
        if check_result(gs,p,r,job,ids,ad):
            if pooled:writers.confirmed(s,p,r)
            elif s.get('team'):team.confirmed(s,p,r)
            if r.get('recovery_probe') and r['at']>s['blocked_at']:release(s,p)
        return False
    def needs_grant():
        if not rotating:return g.current(d,p)
        if ad:return ads.missing(p)
        row=d.execute('select status,position from accounts where id=?',(p,)).fetchone()
        return bool(row and row[0] in rotation.NEEDS and json.loads(row[1]).get('scope')=='ai')
    if not needs_grant():
        row=d.execute('select status from accounts where id=?',(p,)).fetchone()
        if (ad and ads.readable(p)) or (not ad and row and row[0]=='ok'):update(job,'resolved')
        else:update(job,'retry',REVIEW_DELAY,'status_changed')
        return False
    kind=kind_for(gs,p,job['kind'])
    job['kind']=kind
    if not kind:
        update(job,'outside',DAY)
        return False
    if not can_write:
        update(job,'ready')
        return False
    writer='1'
    if s.get('team'):
        actor,next_cursor,writer=team.select(s,gs,p,disabled,r)
    else:actor,next_cursor=rotation.candidate(s,gs,p,disabled,r) if rotating else ('913',0)
    if not actor:
        if s['phase']=='cooldown':update(job,'retry',INTERVAL,'pilot_not_eligible')
        elif rotating and any((TARGETS[a].graph,p) not in disabled for a in (s.get('team') or rotation.ROTATION)):
            update(job,'retry',REVIEW_DELAY,'no_eligible_recipient')
        else:update(job,'revoked')
        return False
    target=TARGETS[actor]
    before=g.pair(gs,p,target.member) if rotating else g.pair(gs,p)
    desired=g.tasks_for(before)
    pilot=s['phase']=='cooldown'
    path=g.RECEIPTS/(p+'.json')
    if r:log('previous',page=p,receipt=r)
    entry=dict(page=p,business=g.BM,system_user=target.member,source=kind,at=g.ts(),
               before=before,desired=desired,result='existing')
    if rotating:
        job['operator']=actor
        entry.update(operator=actor,graph_user=target.graph)
    if desired==before:
        if rotating:s['cursor']=next_cursor
        if check_result(gs,p,entry,job,ids,ad) and s.get('team'):team.confirmed(s,p,entry)
        return False
    if rotating:
        if s.get('team'):
            g.require(writer and writer in gs.writers and
                      team.writer_for(s,gs,p,disabled,actor,r)==writer,'issuer_changed')
        if pooled:
            g.require(writers.choose(s,gs,p,disabled,r)==writer,'writer_changed')
            g.require(writers.budget(s,g.ts())>0,'batch_limit')
        g.require(actor in (s.get('team') or rotation.ROTATION) and p in rotation.validate_scope(s) and
                  (ads.posts(p) if ad else inventory()[0].get(p))==ids,'scope_changed')
        g.require(g.pair(gs,p,target.member)==before,'tasks_changed')
    g.require(not PAUSE.exists() and needs_grant(),'status_changed')
    if MARKER.exists():
        m=g.read(MARKER)
        g.require(pilot and s['blocked_at']==m['at'] and
                  g.ts()>=restriction_due(m),'new_restriction')
    g.require(g.ts()-s['last_write']>=GAP,'spacing')
    entry.update(result='intent',recovery_probe=pilot,at=g.ts())
    update(job,'pending',REVIEW_DELAY,'intent')
    s['last_write']=g.ts()
    if app_probe(s):s['next']=s['last_write']+INTERVAL
    if rotating:s['cursor']=next_cursor
    if rotating:entry['writer']=writer
    if pooled:
        writers.reserve(s,writer,s['last_write'])
        job['writer']=writer
        entry['writer_graph']=gs.graphs[writer]
        atomic(path,entry)
    save(s)
    log('intent',page=p,receipt=entry)
    if not pooled:atomic(path,entry)
    try:
        key=writers.RECORD[writer] if pooled else TARGETS[writer].info
        ok=g.assign(gs[key],p,desired,target.member) if rotating else g.assign(gs['1'],p,desired)
        entry['result']='accepted' if ok else 'unknown'
    except g.Failure as e:
        entry['result']=str(e)
        if hasattr(e,'retry_after'):entry['retry_after']=e.retry_after
        atomic(path,entry)
        log('response',page=p,result=str(e))
        if is_limit(str(e)):
            if pooled and not writers.shared(e):
                writers.hold(s,writer,str(e),p,actor,getattr(e,'retry_after',0))
                h=s['writer_holds'][writer]
                gs.writers.discard(writer)
                if retryable(str(e)):update(job,'retry',h['next']-g.ts(),str(e))
                else:update(job,'pending',REVIEW_DELAY,str(e))
                save(s)
                return True
            delay=getattr(e,'retry_after',0)
            if retryable(str(e)):update(job,'ready',restriction_delay(str(e),delay),str(e))
            stop_for(s,str(e),delay)
            return True
        if str(e).startswith(('graph_400_','graph_403_')):
            update(job,'review',REVIEW_DELAY,str(e))
            if s.get('team') and str(e).startswith(team.ACCESS_ERRORS):
                team.mark_refusal(s,gs,p,entry,job)
                if entry.get('access_refused'):return True
        if '_190_' in str(e):raise
    else:
        atomic(path,entry)
        log('response',page=p,result=entry['result'])
    time.sleep(2)
    if check_result(gs,p,entry,job,ids,ad):
        if pooled:writers.confirmed(s,p,entry)
        elif s.get('team'):team.confirmed(s,p,entry)
        if pilot and entry['result'] in ('accepted','unknown'):release(s,p)
    return True

def order(s,now):
    due=[p for p,j in s['jobs'].items() if j['status'] in ('ready','retry','pending','review','outside') and j['due']<=now]
    def priority(p):
        j=s['jobs'][p]
        # Prefer the previously refused Page and original recipient for the recovery check.
        prior=s.get('phase')=='cooldown' and is_limit(j.get('error',''))
        recovery=any(h.get('page')==p and h['next']<=now for h in s.get('writer_holds',s.get('holds',{})).values())
        return (not prior,not recovery,not j.get('denied'),j['due'],j.get('priority',1),p)
    work=sorted((p for p in due if s['jobs'][p]['status'] in ('ready','retry')),key=priority)
    pending=sorted((p for p in due if s['jobs'][p]['status'] in ('pending','review')),key=priority)
    outside=sorted((p for p in due if s['jobs'][p]['status']=='outside'),key=priority)
    # Keep the six preflight-only receipts and the previously refused Page eligible.
    limit=len(rotation.ROTATION) if s.get('mode')=='ai' and s.get('rounds')==0 and s['phase']=='active' else LIMIT
    if s.get('team_intro'):limit=2
    if s.get('issuers'):
        # A Page with no BM relationship consumes no assignment. Read ahead
        # within a bounded set, counting actual intents separately in tick().
        remaining=writers.budget(s,now)
        limit=(remaining+LIMIT) if remaining>0 else 0
    return [(p,False) for p in pending[:5]]+[(p,True) for p in work[:limit]]+[(p,False) for p in outside[:5]]

def tick():
    s=g.read(STATE) if STATE.exists() else seed(g.scope())
    rotating=s.get('mode')=='ai'
    pooled=bool(s.get('issuers'))
    if rotating:allowed=rotation.validate_scope(s)
    else:
        allowed=g.scope()
        g.require(set(s['jobs'])==allowed and s['scope']==g.SNAPSHOT,'frozen_scope_changed')
    now=g.ts()
    if gates(s)=='paused':
        save(s)
        atomic(PUBLIC,dict(phase='paused',next=0,checked_at=now,counts=count(s),total=len(allowed)))
        return
    if s['phase']=='complete' or now<s['next']:
        if (not STATE.exists() or not PUBLIC.exists() or g.read(STATE)!=s or
            g.read(PUBLIC).get('phase')=='paused'):save(s)
        return
    slots=writers.budget(s,now) if pooled else LIMIT
    batch=order(s,now)
    if not batch:
        future=[j['due'] for j in s['jobs'].values() if j['status'] in ('outside','retry','pending','ready','review')]
        if pooled and writers.budget(s,now)<=0:s['next']=slot(min(s['write_times'])+INTERVAL)
        elif future:s['next']=slot(min(future))
        else:s.update(phase='complete',next=0)
        save(s)
        return
    # Reserve the next slot durably before attempting any network writes.
    initial_pair=rotating and (s['rounds']==0 or s.pop('team_intro',False)) and s['phase']=='active'
    s['next']=now+INTERVAL if app_probe(s) else slot(now+(INTERVAL if initial_pair else 1))
    s['rounds']+=1
    if s['phase']=='active':s['reason']=''
    save(s)
    gs={}
    disabled=set()
    try:
        live=inventory()[0]
        if rotating:
            reviewers={owner(r) for p,write in batch if not write and (r:=previous(p))}
            if pooled:
                gs=writers.connect(s,disabled,reviewers)
            else:
                gs=team.connect(disabled,reviewers) if s.get('team') else rotation.connect(disabled,reviewers)
            s['operator_errors']=gs.errors
            if pooled:save(s)
        else:gs=g.connections(disabled)
        with closing(source(BASE/'fb'/'events.sqlite3')) as d:
            for p,can_write in batch:
                if PAUSE.exists():break
                if pooled and can_write and slots<=0:continue
                job=s['jobs'][p]
                is_probe=s['phase']=='cooldown'
                if can_write and s['last_write']:
                    remaining=s['last_write']+GAP+1-g.ts()
                    if remaining>0:time.sleep(remaining)
                if PAUSE.exists():break
                sent_before=s['last_write']
                try:
                    with g.lock():process(s,gs,d,live,disabled,p,can_write)
                except Exception as e:
                    error=str(e) if isinstance(e,g.Failure) else type(e).__name__
                    if pooled:
                        if is_limit(error) and writers.shared(error):raise
                        if is_limit(error) or '_190_' in error:writers.bind_error(s,gs,error,e)
                    elif is_limit(error) or '_190_' in error:raise
                    if job['status'] not in ('pending','review'):update(job,'retry',INTERVAL,error)
                    log('page_error',page=p,error=error)
                    if error=='new_restriction' or (not pooled and (
                            error in ('disagreement','tasks_changed') or error.startswith(('graph_400_200_','graph_403_200_')))):break
                finally:
                    if s['last_write']!=sent_before:
                        slots-=1
                        if app_probe(s):
                            # Reconcile an uncertain probe by reading its original
                            # receipt next round, without resending the assignment.
                            if job['status']=='pending':job['due']=s['next']
                        else:s['next']=max(s['next'],slot(s['last_write']+900))
                    save(s)
                    if pooled and job['status']=='granted':ads.queue_rescan(p,log)
                # A pending receipt stays on its original member. Independent Pages
                # can continue in the multi-administrator queue.
                if rotating and (not pooled or is_probe) and s['last_write']!=sent_before and job['status'] in ('pending','review'):
                    if is_probe and not app_probe(s):s['next']=max(s['next'],slot(g.ts()+REVIEW_DELAY))
                    log('batch_stopped',page=p,reason=job.get('error') or 'check_assignment')
                    break
                if s['phase']=='cooldown' and not is_probe:break
                if is_probe and (s['last_write']!=sent_before or s['phase']=='active'):
                    if s['phase']=='cooldown' and not app_probe(s) and job['status']=='pending':
                        s['next']=max(s['next'],slot(g.ts()+REVIEW_DELAY))
                    break
    except Exception as e:
        error=str(e) if isinstance(e,g.Failure) else type(e).__name__
        if is_limit(error):stop_for(s,error,getattr(e,'retry_after',0))
        else:
            if not app_probe(s):
                s['reason']=error
                s['next']=max(s['next'],slot(g.ts()+(INTERVAL if pooled else REVIEW_DELAY)))
            log('check_error',reason=error)
    finally:
        for c in gs.values():c.c.close()
        save(s)

if __name__=='__main__':
    import fcntl
    os.umask(0o077)
    if '--ai' in sys.argv:wait_for_app_probe()
    with (g.ROOT/'schedule.lock').open('a') as handle:
        fcntl.flock(handle,fcntl.LOCK_NB|fcntl.LOCK_EX)
        if '--activate-ai' in sys.argv:rotation.activate(sys.modules[__name__])
        if '--ai' in sys.argv:g.require(g.read(STATE).get('mode')=='ai','not_enrolled')
        tick()
        current=g.read(STATE)
        if 'ad_scope' in current:
            if PAUSE.exists():current.update(phase='paused',next=0)
            try:ads.report(current)
            except Exception as exc:log('ad_report_error',reason=type(exc).__name__)
        print(json.dumps(g.read(PUBLIC)))
