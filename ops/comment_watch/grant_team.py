"""Verified administrators assign one eligible comment reader per Page."""
from collections import Counter
from fb_targets import TARGETS,owner
import grant_913 as g
import grant_rotation as rot

MEMBERS=('1','248','913')
ADMINS=('248','1')
REVIEW='76'
ACCESS_ERRORS=('graph_400_10_','graph_403_10_','graph_400_200_','graph_403_200_',
               'graph_400_283_','graph_403_283_')


def connect(disabled,reviewers):
    # A system user can receive MODERATE, but is never an administrator here.
    from schedule_913 import is_limit
    actors=set(MEMBERS)|set(reviewers)
    rows=g.fetch(disabled,rotate=True,actors=actors)
    gs=rot.Sessions()
    gs.writers=set()
    gs.readers=[]
    try:
        for k in ('177',REVIEW,'1'):
            try:
                expected={'177':('248',TARGETS['248'].graph),'1':('1',TARGETS['1'].graph),
                          REVIEW:('97','122104698489533334')}[k]
                g.require(k in rows and rows[k][:2]==expected,'admin_identity')
                gs[k]=g.validate((k,rows[k]))[1]
                perms=gs[k].api('me/permissions',limit=200)['data']
                g.require(any(x['permission']=='business_management' and x['status']=='granted'
                              for x in perms),'missing_business_management')
                gs.readers.append(k)
                if k!=REVIEW:gs.writers.add(expected[0])
            except g.Failure as exc:
                if is_limit(str(exc)):raise
                if k!=REVIEW:gs.errors['248' if k=='177' else '1']=str(exc)
        g.require(len(gs.readers)>=2,'two_administrators_required')
        gs.readers=tuple(gs.readers[:2])
        for actor in sorted(actors):
            t=TARGETS[actor]
            try:
                g.require(t.info in rows and rows[t.info][:2]==(actor,t.graph),'operator_missing')
                if t.info not in gs:gs[t.info]=g.Graph(rows[t.info][2])
                token=gs[t.info]
                selected=rot.check_member(token,actor)
                if actor=='913':
                    secret=token.c.headers['Authorization'].removeprefix('Bearer ')
                    selected=rot.selected_pages(token.api('debug_token',input_token=secret)['data'],t.graph)
                gs.selections[actor]=selected
                gs.actors.add(actor)
            except g.Failure as exc:
                if is_limit(str(exc)):raise
                gs.errors[actor]=str(exc)
        g.require(gs.actors,'no_verified_operators')
        return gs
    except Exception:
        for client in gs.values():client.c.close()
        raise


def held(state,actor,page,prior):
    hold=state.get('holds',{}).get(actor)
    if not hold:return False
    # Elapsed time alone never releases a previously refused actor.
    return not (page==hold['page'] and g.ts()>=hold['next'] and prior
                and owner(prior)==actor and prior.get('writer')==actor and
                prior.get('result')==hold['reason'])


def eligible(state,gs,page,disabled,actor,prior):
    t=TARGETS[actor]
    return ((t.graph,page) not in disabled and gs.covers(actor,page) and
            (bool(state.get('issuers')) or not held(state,actor,page,prior)))


def writer_for(state,gs,page,disabled,actor,prior):
    if state.get('issuers'):
        return gs.active_writer
    # Personal admins assign themselves. 913 receives access from a qualified
    # administrator. Never move a restricted or uncertain write to another sender.
    writers=(actor,) if actor!='913' else ADMINS
    if prior and not prior.get('access_refused') and prior.get('result')!='not_submitted':
        writers=(prior.get('writer'),)
    for writer in writers:
        if writer in gs.writers and eligible(state,gs,page,disabled,writer,prior):return writer


def select(state,gs,page,disabled,receipt):
    cursor=state['cursor']
    refused=receipt and receipt.get('access_refused')
    prior=receipt if receipt and not refused and receipt.get('result')!='not_submitted' else None
    if refused:
        # A recorded permission rejection is eligible for reconsideration only
        # if both readers still see the same assignment as before the request.
        g.require(receipt['result'].startswith(ACCESS_ERRORS) and
                  g.pair(gs,page,TARGETS[owner(receipt)].member)==receipt['before'],'tasks_changed')
    if prior:
        candidates=[owner(prior)]
    else:
        candidates=[MEMBERS[(cursor+i)%len(MEMBERS)] for i in range(len(MEMBERS))]
    available=[a for a in candidates if a in MEMBERS and a in gs.actors and
               eligible(state,gs,page,disabled,a,receipt)]
    if not prior:
        # Prefer a verified existing assignment over adding a second moderator.
        for actor in available:
            if 'MODERATE' in gs[gs.readers[0]].tasks(page,TARGETS[actor].member):
                return actor,cursor,None
    skipped=state['jobs'][page].get('denied',{})
    for actor in available:
        if not prior and skipped.get(actor,0)>g.ts():continue
        writer=writer_for(state,gs,page,disabled,actor,receipt)
        if writer:return actor,(MEMBERS.index(actor)+1)%len(MEMBERS),writer
    return None,cursor,None


def mark_refusal(s,gs,page,entry,job):
    from schedule_913 import update,INTERVAL,REVIEW_DELAY,log
    if not entry['result'].startswith(ACCESS_ERRORS):return
    current=g.pair(gs,page,entry['system_user'])
    if entry['before']!=current:return
    entry.update(access_refused=True,observed=current,confirmed=False,verified_at=g.ts())
    g.atomic(g.RECEIPTS/(page+'.json'),entry)
    job.setdefault('denied',{})[entry['operator']]=g.ts()+REVIEW_DELAY
    update(job,'retry',INTERVAL,entry['result'])
    log('permission_refused',page=page,operator=entry['operator'],writer=entry['writer'])


def confirmed(s,page,receipt):
    from schedule_913 import verified,log
    actor=owner(receipt)
    hold=s.get('holds',{}).get(actor)
    if (hold and page==hold['page'] and verified(receipt) and
        receipt.get('verified_at',0)>=hold['next'] and receipt.get('at',0)>=hold['next']):
        del s['holds'][actor]
        log('member_restored',operator=actor,page=page)


def summary(s):
    if s.get('issuers'):
        import grant_writers
        return grant_writers.summary(s)
    holds=s.get('holds',{})
    unavailable=dict(s.get('operator_errors',{}))
    unavailable.update({a:h['reason'] for a,h in holds.items()})
    return dict(operators=list(MEMBERS),unavailable=unavailable,
                holds={a:h['next'] for a,h in holds.items()},
                by_operator=dict(Counter(j.get('operator','913') for j in s['jobs'].values()
                                         if j['status']=='granted')))
