"""Scoped assignment to an already validated BM member, with a single shared write budget."""
import hashlib
import json
from collections import Counter
from contextlib import closing
import grant_913 as g
import facebook
from engine import BASE,source,atomic
from fb_targets import TARGETS,ROTATION,choose,owner

NEEDS=("missing_pages_read_user_content","no_page_authorization","http_400:190","http_401:190")
SCOPE=g.ROOT/'scope-ai.json'
REQUIRED={'pages_show_list','pages_read_engagement','pages_read_user_content','pages_manage_engagement'}

def selected_pages(data,graph):
    """Intersect only explicit Page selections. No list still needs a real read."""
    g.require(isinstance(data,dict) and data.get('is_valid') is True and
              data.get('user_id')==graph,'scope_identity')
    selected=None
    scopes=data.get('granular_scopes',[])
    g.require(isinstance(scopes,list),'invalid_scope_targets')
    for item in scopes:
        g.require(isinstance(item,dict),'invalid_scope_targets')
        if item.get('scope') not in REQUIRED or 'target_ids' not in item:continue
        ids=item['target_ids']
        g.require(isinstance(ids,list) and all(isinstance(p,str) and p.isdecimal() for p in ids),
                  'invalid_scope_targets')
        selected=set(ids) if selected is None else selected.intersection(ids)
    return selected

def check_member(token,actor):
    target=TARGETS[actor]
    g.require(token.api('me',fields='id').get('id')==target.graph,'wrong_identity')
    perms=token.api('me/permissions',limit=200).get('data',[])
    g.require(REQUIRED<={r['permission'] for r in perms if r['status']=='granted'},'target_scopes')
    if actor!='913':
        memberships=token.api('me/business_users',fields='id,business,role',limit=200).get('data',[])
        g.require(any(x['id']==target.member and x.get('business',{}).get('id')==g.BM
                      for x in memberships),'wrong_member')
        # Read this user's own scope selections once per batch, never log the request.
        credential=token.c.headers['Authorization'].removeprefix('Bearer ')
        data=token.api('debug_token',input_token=credential).get('data') or {}
        return selected_pages(data,target.graph)

class Sessions(dict):
    def __init__(self):
        super().__init__()
        self.actors=set()
        self.errors={}
        self.selections={}

    def covers(self,actor,page):
        selected=self.selections.get(actor)
        return selected is None or page in selected

def connect(disabled,reviewers=()):
    actors=set(ROTATION)|set(reviewers)
    rows=g.fetch(disabled,rotate=True,actors=actors)
    gs=Sessions()
    try:
        for k in ('1','76'):
            g.require(rows[k][:2]=={'1':('1',TARGETS['1'].graph),'76':('97','122104698489533334')}[k],'admin_identity')
            gs[k]=g.validate((k,rows[k]))[1]
        for a,t in TARGETS.items():
            if a not in actors:continue
            try:
                g.require(t.info in rows and rows[t.info][:2]==(a,t.graph),'operator_missing')
                if t.info not in gs:gs[t.info]=g.Graph(rows[t.info][2])
                gs.selections[a]=check_member(gs[t.info],a)
                gs.actors.add(a)
            except g.Failure as exc:
                # Never switch recipients on a platform restriction.
                parts=str(exc).split('_')
                if len(parts)>2 and parts[0]=='graph' and (parts[1]=='429' or parts[2] in ('368','4','17','32','613','80001')):raise
                gs.errors[a]=str(exc)
        g.require(gs.actors,'no_verified_operators')
        return gs
    except Exception:
        for t in gs.values():t.c.close()
        raise

def fingerprint(ids):
    return hashlib.sha256(json.dumps(sorted(ids)).encode()).hexdigest()

def validate_scope(state):
    snapshot=g.read(SCOPE)
    pages=set(snapshot['pages'])
    extra=set()
    if 'ad_scope' in state:
        ad=state['ad_scope']
        extra=set(ad['extra'])
        g.require(ad['digest']==fingerprint(extra) and not extra.intersection(pages)
                  and set(ad['shared'])<=pages,'frozen_ad_scope_changed')
    members=list(ROTATION)
    if state.get('team'):
        from grant_team import MEMBERS
        members=list(MEMBERS)
        g.require(state['team']==members,'changed_operators')
    g.require(snapshot['business']==g.BM and snapshot['rotation']==members
              and snapshot['digest']==state['scope']==fingerprint(pages)
              and set(state['jobs'])==pages|extra,'frozen_scope_changed')
    return pages|extra

def start_pair(schedule,probe):
    """Change only recipients and the due time after the original probe succeeded."""
    state=g.read(schedule.STATE)
    snap=g.read(SCOPE)
    receipt=schedule.previous(probe)
    g.require(state['phase']=='active' and state['mode']=='ai' and not schedule.MARKER.exists()
              and not schedule.PAUSE.exists() and state['rounds']==0
              and schedule.verified(receipt) and owner(receipt)=='913' and receipt.get('recovery_probe')
              and receipt['at']>state['blocked_at'] and state['completed_probe']>=receipt['verified_at']
              and state['jobs'][probe]['status']=='granted','recovery_not_confirmed')
    g.require(snap['business']==g.BM and snap['rotation']==['913','1','9','913','1','73']
              and snap['digest']==state['scope']==fingerprint(snap['pages'])
              and set(snap['pages'])==set(state['jobs']),'scope_changed')
    atomic(SCOPE,dict(snap,rotation=list(ROTATION)))
    validate_scope(state)
    state.update(cursor=ROTATION.index('248'),next=g.ts())
    schedule.log('rotate',operators=list(ROTATION),probe=probe,scope=state['scope'])
    schedule.save(state)

def enroll(previous,live,positions,read_receipt,now):
    # Keep audit files and existing authorization receipts. An accepted/uncertain
    # request stays bound to its original operator and is never enqueued as new.
    g.require(previous['scope']==g.SNAPSHOT and set(previous['jobs'])==g.scope(),'prior_scope')
    jobs={}
    for p in live:
        status=positions.get(p)
        old=previous['jobs'].get(p)
        r=read_receipt(p)
        if status not in NEEDS and not r and not (old and old['status'] in ('pending','review')):continue
        job=old.copy() if old else dict(kind='',status='ready',due=0,priority=1)
        if r:
            job['operator']=owner(r)
            if r.get('confirmed') and r.get('probe',{}).get('read_ok') and not r.get('revoked'):
                job.update(status='granted')
            elif not r.get('revoked') and r.get('result') not in ('not_submitted','graph_400_368_1390008'):
                job.update(status='pending',due=now)
        if job['status'] in ('ready','retry') and status not in NEEDS:job.update(status='resolved')
        if job['status']=='outside':job['due']=now+86400
        jobs[p]=job
    scope=dict(business=g.BM,rotation=list(ROTATION),pages=sorted(jobs),digest=fingerprint(jobs),created=now)
    state=dict(previous,mode='ai',scope=scope['digest'],jobs=jobs,cursor=0)
    return scope,state

def activate(schedule):
    state=g.read(schedule.STATE)
    if state.get("mode")=="ai":
        validate_scope(state)
        return
    live=facebook.inventory()[0]
    with closing(source(BASE/'fb'/'events.sqlite3')) as db:
        positions=dict(db.execute('select id,status from accounts'))
    snapshot,new=enroll(state,live,positions,schedule.previous,g.ts())
    g.require(state['phase']=='cooldown' and schedule.MARKER.exists() and new['next']>g.ts(),'expected_hold')
    atomic(SCOPE,snapshot)
    validate_scope(new)
    schedule.save(new)
    schedule.log("enrolled",pages=len(new["jobs"]),scope=new["scope"],counts=schedule.count(new))

def candidate(s,gs,p,disabled,r):
    # A refusal during the recovery canary always stays on its original identity.
    prior=owner(r) if r and r.get('result')!='not_submitted' else None
    if prior:
        a=prior
        g.require(a in ROTATION and a in gs.actors,'recipient_unavailable')
        if (TARGETS[a].graph,p) in disabled or not gs.covers(a,p):return None,s['cursor']
        return a,(ROTATION.index(a)+1)%len(ROTATION)
    return choose(s['cursor'],{a for a in gs.actors if gs.covers(a,p)},disabled,p)

def summary(s):
    if s.get('team'):
        import grant_team
        return grant_team.summary(s)
    return dict(operators=list(ROTATION),by_operator=dict(Counter(
        j.get('operator','913') for j in s['jobs'].values() if j['status']=='granted')),
        unavailable=s.get('operator_errors',{}))
