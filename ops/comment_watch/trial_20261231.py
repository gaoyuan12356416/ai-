"""One requested social Page test. Not a timer entry point or a queue release."""
import os,shutil,time,json
from contextlib import closing
import grant_913 as g
import grant_rotation as rot
import grant_team as team
import grant_writers as writers
import schedule_913 as q
from fb_targets import TARGETS
from engine import source,BASE

PAGE='1455087907691962'
WRITER='954'
ACTOR='1'
BLOCK=1798707924
TAG='single-social-20261231-1758'

def guard(s):
    mark=g.read(q.MARKER)
    g.require(not q.PAUSE.exists() and s['phase']=='cooldown' and
              s['blocked_at']==mark['at']==BLOCK and s['reason']==mark['reason']=='graph_403_4_0'
              and mark['after']==q.COLD and g.ts()<min(s['next'],BLOCK+7200),'changed_hold')
    g.require(PAGE in rot.validate_scope(s) and not q.ads.added(s,PAGE)
              and s['jobs'][PAGE]['status']=='ready' and s['jobs'][PAGE]['due']<=g.ts()
              and q.previous(PAGE) is None and TAG not in s,'already_attempted_or_not_ready')
    g.require(s['issuers']==list(writers.ORDER) and writers.ORDER[s['writer_cursor']]==WRITER
              and team.MEMBERS[s['cursor']]==ACTOR and not s['writer_holds'].get(WRITER)
              and not s['writer_holds'].get(writers.REVIEW) and writers.budget(s,g.ts())>0
              and g.ts()-s['last_write']>=q.GAP,'rotation_or_spacing')

def connect(s,gs,disabled):
    admins=(WRITER,writers.REVIEW)
    auth=g.fetch(disabled,rotate=True,actors=set(team.MEMBERS),writer_ids=[writers.RECORD[x] for x in admins])
    gs.graphs={};gs.writers={WRITER}
    for a in admins:
        key=writers.RECORD[a]
        gs[key]=writers.admin_client(a,auth)
        gs.graphs[a]=auth[key][1]
    # Use the two fresh identity checks here; keep the previous batch's status in the queue.
    checked=dict(s,writer_errors={k:v for k,v in s['writer_errors'].items() if k not in admins})
    g.require(writers.bind(checked,gs,PAGE,disabled,None,True) and gs.active_writer==WRITER,'no_writer')
    for a in team.MEMBERS:
        client,selection=writers.member_client(a,auth)
        gs[TARGETS[a].info]=client
        gs.actors.add(a)
        gs.selections[a]=selection

def submit(s,gs,disabled,db):
    p=PAGE
    t=TARGETS[ACTOR]
    ids=q.inventory()[0].get(p)
    g.require(ids and q.kind_for(gs,p,'owned_pages')=='owned_pages','not_owned_ai_page')
    actor,cursor,writer=team.select(s,gs,p,disabled,None)
    g.require((actor,writer)==(ACTOR,WRITER) and g.pair(gs,p,t.member)==[],'existing_or_changed')
    g.require(q.inventory()[0].get(p)==ids and g.pair(gs,p,t.member)==[],'scope_or_tasks_changed')
    row=db.execute('select status,position from accounts where id=?',(p,)).fetchone()
    g.require(row and row[0]=='missing_pages_read_user_content' and json.loads(row[1]).get('scope')=='ai','status_changed')
    guard(s)
    g.require(s==g.read(q.STATE),'queue_changed')
    backup=BASE/'backup'/(TAG+'-'+str(g.ts()))
    backup.mkdir(mode=0o700)
    for f in (q.STATE,q.PUBLIC,q.MARKER,rot.SCOPE):shutil.copy2(f,backup/f.name)
    print('backup',backup,flush=True)
    entry=dict(page=p,business=g.BM,system_user=t.member,source='owned_pages',before=[],
               desired=g.tasks_for([]),result='intent',trial=TAG,recovery_probe=False,at=g.ts(),
               operator=actor,graph_user=t.graph,writer=writer,writer_graph=gs.graphs[writer])
    path=g.RECEIPTS/(p+'.json')
    job=s['jobs'][p]
    job.update(operator=actor,writer=writer)
    q.update(job,'pending',q.REVIEW_DELAY,'intent')
    s.update(cursor=cursor,last_write=entry['at'])
    s[TAG]=p
    writers.reserve(s,writer,entry['at'])
    g.atomic(path,entry)
    q.save(s)
    q.log('intent',page=p,receipt=entry)
    try:
        accepted=g.assign(gs[writers.RECORD[writer]],p,entry['desired'],t.member)
        entry['result']='accepted' if accepted else 'unknown'
    except g.Failure as exc:
        entry['result']=str(exc)
        if hasattr(exc,'retry_after'):entry['retry_after']=exc.retry_after
    g.atomic(path,entry)
    result=entry['result']
    q.log('response',page=p,result=result)
    print('response',p,writer,actor,result,flush=True)
    if q.is_limit(result):
        if writers.shared(result):
            if q.retryable(result):q.update(job,'ready',q.COLD,result)
            q.stop_for(s,result,entry.get('retry_after',0))
        else:
            writers.hold(s,writer,result,p,actor,entry.get('retry_after',0))
            if q.retryable(result):q.update(job,'retry',s['writer_holds'][writer]['next']-g.ts(),result)
            q.save(s)
        return
    time.sleep(2)
    try:
        q.check_result(gs,p,entry,job,ids)
    finally:
        q.save(s)
        print('verified',q.verified(entry),'observed',entry.get('observed'),'probe',entry.get('probe'),
              'job',job['status'],'phase',s['phase'],'next',s['next'],flush=True)

def main():
    import fcntl
    os.umask(0o077)
    with (g.ROOT/'schedule.lock').open('a') as handle:
        fcntl.flock(handle,fcntl.LOCK_EX|fcntl.LOCK_NB)
        s=g.read(q.STATE)
        guard(s)
        gs=rot.Sessions()
        disabled=set()
        try:
            connect(s,gs,disabled)
            with g.lock(),closing(source(BASE/'fb'/'events.sqlite3')) as db:
                submit(s,gs,disabled,db)
        finally:
            for client in gs.values():client.c.close()

if __name__=='__main__':
    try:main()
    except g.Failure as exc:print('stop',str(exc),getattr(exc,'retry_after',None));raise SystemExit(1)
    except Exception as exc:print('stop',type(exc).__name__);raise SystemExit(1)
