"""The requested Page checks and subsequent 913 enrollment. No timer entry point."""
import json,os,shutil,sys,time
from pathlib import Path
import ads_grants as ads
import grant_913 as g
import grant_rotation as rotation
import schedule_913 as queue
from fb_targets import TARGETS
from engine import BASE

PAGES={'1':'1293115223896261','248':'1327433573796158'}
BLOCK=1797959375
ERROR='graph_400_368_1390008'
UNTIL=1798041600  # midnight after the requested test in Asia/Shanghai
TAG='ad-self-check-20261223'
SYSTEM_PAGE='1382273124976726'
SECOND_BLOCK=1798018612

def sender(actor):
    return '248' if actor=='913' else actor


def eligible(state,actor,page,prior,mark,now):
    if actor=='913':
        g.require(page==SYSTEM_PAGE and now<UNTIL and prior is None and
                  ads.added(state,page) and state['last_write']==1798018608 and
                  state.get(TAG)==PAGES and mark['at']==SECOND_BLOCK,'changed_ad_trial')
        successful=queue.previous(PAGES['248'])
        denied=queue.previous(PAGES['1'])
        g.require(queue.verified(successful) and successful['writer']=='248' and
                  denied['result']==ERROR and denied['writer']=='1' and not denied.get('retry_after'),
                  'comparison_changed')
    else:g.require(PAGES.get(actor)==page and actor in rotation.ROTATION and now<UNTIL,'not_requested')
    g.require(not queue.PAUSE.exists() and state['phase']=='cooldown' and
              state['blocked_at']==mark['at']==(SECOND_BLOCK if actor=='913' else BLOCK) and mark['reason']==ERROR and
              now<state['next'] and now-state['last_write']>=queue.GAP,'hold_changed')
    g.require(state['jobs'][page]['status']=='ready' and page in rotation.validate_scope(state)
              and page in state['ad_scope']['shared']+state['ad_scope']['extra'],'page_scope')
    if actor=='1':
        g.require(prior and prior.get('result')==ERROR and prior.get('at')==1797959368
                  and prior.get('before')==[] and prior.get('desired')==['MODERATE']
                  and prior.get('writer')==actor==queue.owner(prior) and not prior.get('confirmed')
                  and not prior.get('revoked') and not prior.get('trial'),'changed_refusal')
    else:g.require(prior is None,'already_attempted')
    g.require(actor not in state.get(TAG,{}),'already_recorded')


def preflight(gs,disabled,actor,page):
    target=TARGETS[actor]
    issuer=sender(actor)
    writer=gs[TARGETS[issuer].info]
    g.require(all(a in gs.actors and gs.covers(a,page) and (TARGETS[a].graph,page) not in disabled
                  for a in (issuer,actor)),'not_eligible')
    if actor=='913':
        user=gs[target.info]
        credential=user.c.headers['Authorization'].removeprefix('Bearer ')
        choice=rotation.selected_pages(user.api('debug_token',input_token=credential)['data'],target.graph)
        g.require(choice is None or page in choice,'page_not_selected')
    roles=writer.api('me/businesses',fields='id,permitted_roles',limit=200)['data']
    g.require(any(r['id']==g.BM and 'ADMIN' in r.get('permitted_roles',[]) for r in roles),'not_admin')
    perms=writer.api('me/permissions',limit=200)['data']
    g.require(any(x['permission']=='business_management' and x['status']=='granted' for x in perms),
              'business_management')
    g.require(writer.pages(g.BM+'/owned_pages',page) and writer.tasks(page,target.member)==[]
              and g.pair(gs,page,target.member)==[],'existing_or_not_owned')
    ids=ads.posts(page)
    g.require(ads.missing(page) and ids,'no_longer_missing')
    return ids


def snapshot(actor,page,before):
    path=BASE/'backup'/(TAG+'-'+actor+'-'+str(g.ts()))
    path.mkdir(mode=0o700)
    for f in (queue.STATE,queue.MARKER,queue.PUBLIC,rotation.SCOPE):
        shutil.copy2(f,path/f.name)
    g.atomic(path/'before.json',dict(actor=actor,writer=sender(actor),page=page,prior=before,tasks=[],business=g.BM))
    print('backup',path,flush=True)


def submit(s,gs,actor,page,prior,ids):
    target=TARGETS[actor]
    writer=gs[TARGETS[sender(actor)].info]
    g.require(prior==queue.previous(page) and g.read(queue.STATE)==s and
              ids==ads.posts(page) and ads.missing(page) and g.pair(gs,page,target.member)==[],
              'preflight_changed')
    eligible(s,actor,page,prior,g.read(queue.MARKER),g.ts())
    job=s['jobs'][page]
    entry=dict(page=page,business=g.BM,system_user=target.member,source='owned_pages',
               before=[],desired=g.tasks_for([]),result='intent',operator=actor,writer=sender(actor),
               graph_user=target.graph,trial=TAG,recovery_probe=False,at=g.ts())
    if prior:queue.log('previous',page=page,receipt=prior)
    job['operator']=actor
    queue.update(job,'pending',queue.REVIEW_DELAY,'intent')
    s.setdefault(TAG,{})[actor]=page
    s['last_write']=entry['at']
    path=g.RECEIPTS/(page+'.json')
    # Commit intent before calling Graph. Never send this trial a second time.
    g.atomic(path,entry)
    queue.save(s)
    queue.log('intent',page=page,receipt=entry)
    try:
        accepted=g.assign(writer,page,entry['desired'],target.member)
        entry['result']='accepted' if accepted else 'unknown'
    except g.Failure as exc:
        code=entry['result']=str(exc)
        if hasattr(exc,'retry_after'):entry['retry_after']=exc.retry_after
        if queue.is_limit(code):
            if queue.retryable(code):queue.update(job,'ready',queue.COLD,code)
            queue.stop_for(s,code,getattr(exc,'retry_after',0))
        elif code.startswith(('graph_400_','graph_403_')):
            queue.update(job,'review',queue.REVIEW_DELAY,code)
    g.atomic(path,entry)
    queue.log('response',page=page,result=entry['result'])
    if queue.is_limit(entry['result']):return
    time.sleep(2)
    # Verify with two independent administrators and request comments using
    # the new Page identity. A trial cannot release the shared batch queue.
    queue.check_result(gs,page,entry,job,ids,ad=True)


def run(actor):
    page=SYSTEM_PAGE if actor=='913' else PAGES[actor]
    s=g.read(queue.STATE)
    prior=queue.previous(page)
    eligible(s,actor,page,prior,g.read(queue.MARKER),g.ts())
    disabled=set()
    gs={}
    try:
        gs=rotation.connect(disabled,{actor})
        target=TARGETS[actor]
        ids=preflight(gs,disabled,actor,page)
        snapshot(actor,page,prior)
        submit(s,gs,actor,page,prior,ids)
    except g.Failure as exc:
        if queue.is_limit(str(exc)):queue.stop_for(s,str(exc),getattr(exc,'retry_after',0))
        raise
    finally:
        for client in gs.values():client.c.close()
        if s.get(TAG,{}).get(actor)==page:
            queue.save(s)
            ads.report(s)
            r=queue.previous(page)
            print(json.dumps({k:r.get(k) for k in ('page','writer','operator','at','result','observed',
                  'confirmed','verified_at','probe','retry_after')}),flush=True)
            print('queue',s['phase'],s['next'],s['jobs'][page]['status'],flush=True)


if __name__=='__main__':
    import fcntl
    os.umask(0o077)
    with (g.ROOT/'schedule.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_NB|fcntl.LOCK_EX)
        with g.lock():run(sys.argv[1])
