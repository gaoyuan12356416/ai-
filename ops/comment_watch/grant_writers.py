"""Separate BM administrators from Page moderators. A receipt never changes writers."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import hashlib

import grant_913 as g
import grant_rotation as rot
import grant_team as team
from fb_targets import TARGETS, owner

# Backend administrator, credential record and fingerprint of the verified app user.
ADMINS = {
    '241': ('172','49a9a261c2dae261ae02'), '296': ('200','691a780d8107fa1c6346'),
    '343': ('219','6cef9fc44da260700317'), '387': ('229','19eed98f040b908cdd77'),
    '397': ('231','65bd03b23001afc52c93'), '471': ('248','571f6ea7500669f796a4'),
    '954': ('395','4fad92f59efd4df9cacb'),
}
ORDER = tuple(ADMINS)
REVIEW = '97'
RECORD = {a:v[0] for a,v in ADMINS.items()} | {REVIEW:team.REVIEW}


def admin_client(a, rows):
    key = RECORD[a]
    g.require(key in rows and rows[key][0] == a, 'admin_missing')
    graph = rows[key][1]
    if a == REVIEW:
        g.require(graph=='122104698489533334','reviewer_identity')
    else:
        g.require(hashlib.sha256(graph.encode()).hexdigest()[:20]==ADMINS[a][1],'admin_identity')
    client = g.validate((key,rows[key]))[1]
    try:
        client.origin = a
        perms = client.api('me/permissions',limit=200)['data']
        g.require(any(p['permission']=='business_management' and p['status']=='granted'
                      for p in perms),'business_management')
        return client
    except Exception:
        client.c.close()
        raise


def member_client(a, rows):
    t = TARGETS[a]
    g.require(t.info in rows and rows[t.info][:2]==(a,t.graph),'operator_missing')
    client = g.Graph(rows[t.info][2])
    client.origin = a
    try:
        pages = rot.check_member(client,a)
        if a == '913':
            data = client.api('debug_token',input_token=rows[t.info][2])['data']
            pages = rot.selected_pages(data,t.graph)
        return client,pages
    except Exception:
        client.c.close()
        raise


def shared(error):
    # An app-wide call limit is different from a restriction on a particular user.
    return str(error).split('_')[2:3] == ['4']


def hold(s, a, error, page=None, actor=None, delay=0):
    import schedule_913 as q
    now = g.ts()
    prev = s['writer_holds'].get(a,{})
    until = max(prev.get('next',0),q.slot(now+max(q.COLD,delay)))
    if prev.get('page') and not page:error=prev['reason']
    data = dict(at=now,next=until,reason=error,page=page or prev.get('page'),
                actor=actor or prev.get('actor'))
    s['writer_holds'][a] = data
    q.log('writer_restricted',writer=a,**data)


def confirmed(s, page, receipt):
    import schedule_913 as q
    writer = receipt.get('writer')
    prior = s['writer_holds'].get(writer)
    if (prior and prior.get('page')==page and prior['actor']==owner(receipt)
            and receipt.get('at',0)>=prior['next'] and q.verified(receipt)):
        del s['writer_holds'][writer]
        q.log('writer_restored',writer=writer,page=page)


def connect(s, disabled, reviewers):
    import schedule_913 as q
    g.require(s['issuers']==list(ORDER),'admin_roster_changed')
    now = g.ts()
    actors = set(team.MEMBERS) | set(reviewers)
    checking = [a for a in (*ORDER,REVIEW)
                if now>=s['writer_holds'].get(a,{}).get('next',0)]
    rows = g.fetch(disabled,rotate=True,actors=actors,writer_ids=[RECORD[a] for a in checking])
    gs = rot.Sessions()
    gs.writers,gs.graphs,gs.active_writer = set(),{},None
    s['writer_errors'] = {}
    errors = []
    def load(a):
        try:
            if a in RECORD:return a,admin_client(a,rows),None,None
            client,pages = member_client(a,rows)
            return a,client,pages,None
        except Exception as exc:
            return a,None,None,exc
    with ThreadPoolExecutor(4) as pool:
        for a,client,pages,exc in pool.map(load,checking+sorted(actors)):
            if exc is not None:
                reason = str(exc) if isinstance(exc,g.Failure) else type(exc).__name__
                if q.is_limit(reason) and shared(reason):
                    errors.append(exc)
                if a in RECORD:
                    s['writer_errors'][a]=reason
                    if q.is_limit(reason) and not shared(reason):
                        hold(s,a,reason,delay=getattr(exc,'retry_after',0))
                else:gs.errors[a]=reason
                continue
            if a in RECORD:
                gs[RECORD[a]]=client
                gs.graphs[a]=rows[RECORD[a]][1]
                if a!=REVIEW:gs.writers.add(a)
                h=s['writer_holds'].get(a)
                if h and not h.get('page'):
                    del s['writer_holds'][a]
                    q.log('writer_read_restored',writer=a)
            else:
                gs[TARGETS[a].info]=client
                gs.selections[a]=pages
                gs.actors.add(a)
    if errors:
        for client in gs.values():client.c.close()
        raise max(errors,key=lambda exc:getattr(exc,'retry_after',0))
    return gs


def choose(s,gs,p,disabled,prior):
    # A definite rate refusal can only be checked on the original Page and sender.
    # An unknown outcome is reconciled by read only before reaching this path.
    start=s['writer_cursor']
    order=ORDER[start:]+ORDER[:start]
    if prior and not prior.get('access_refused') and prior.get('result')!='not_submitted':
        order=(prior.get('writer'),)
    for a in order:
        if a not in gs.writers or (gs.graphs[a],p) in disabled:continue
        h=s['writer_holds'].get(a)
        if h and not (h.get('page')==p and g.ts()>=h['next'] and prior and
                      owner(prior)==h['actor'] and prior.get('writer')==a and
                      prior.get('result')==h['reason']):continue
        return a


def bind(s,gs,p,disabled,prior,write):
    # Always get independent readback. A missing reviewer may be replaced by a
    # different, verified administrator, never by the intended recipient.
    a=choose(s,gs,p,disabled,prior) if write else None
    gs.active_writer=a
    if write and not a:return False
    ids=[]
    for w in (a,REVIEW,*ORDER):
        if not w or w not in gs.graphs or (gs.graphs[w],p) in disabled:continue
        if w!=a and (w in s['writer_holds'] or w in s['writer_errors']):continue
        if RECORD[w] not in ids:ids.append(RECORD[w])
        if len(ids)==2:break
    g.require(len(ids)==2,'two_administrators_required')
    gs.readers=tuple(ids)
    return True


def reserve(s,writer,now):
    import schedule_913 as q
    s['writer_cursor']=(ORDER.index(writer)+1)%len(ORDER)
    s['write_times']=(s['write_times']+[now])[-q.LIMIT:]


def budget(s,now):
    import schedule_913 as q
    return q.LIMIT-sum(t>now-q.INTERVAL for t in s['write_times'])


def bind_error(s,gs,error,exc):
    import schedule_913 as q
    who=getattr(exc,'origin',None)
    if who in RECORD:
        gs.writers.discard(who)
        s['writer_errors'][who]=error
        if q.is_limit(error):
            hold(s,who,error,delay=getattr(exc,'retry_after',0))
    if who in gs.actors:
        gs.actors.discard(who)
        s['operator_errors'][who]=error


def summary(s):
    jobs=list(s['jobs'].values())
    holds=s.get('writer_holds',{})
    return dict(operators=list(team.MEMBERS),issuers=list(ORDER),
                unavailable=s.get('operator_errors',{}),writer_errors=s.get('writer_errors',{}),
                writer_holds={a:{'reason':h['reason'],'next':h['next'],'assignment':bool(h.get('page'))}
                              for a,h in holds.items()},
                previous_writers=list(s.get('former_writers',{})),
                by_writer=dict(Counter(j['writer'] for j in jobs if j.get('writer') in ADMINS and
                                       j['status']=='granted')),
                by_operator=dict(Counter(j.get('operator','913') for j in jobs if j['status']=='granted')))
