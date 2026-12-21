"""Execute only the fixed comment scope using the two verified 913 probes."""
import threading
from contextlib import closing
from collections import Counter
from concurrent.futures import wait,FIRST_COMPLETED,ThreadPoolExecutor
from grant_913 import *

LOCAL=threading.local()
HALT=threading.Event()
WRITE=threading.Lock()
PAUSE=ROOT/'pause'
LAST=0.
CONCURRENCY=1
REASONS=ROOT/'outcomes'
PILOTS=('1230199520187493','1228027153736272')

def restriction(reason):
    parts=reason.split('_')
    return (len(parts)>2 and parts[0]=='graph' and
        (parts[1]=='429' or parts[2] in ('4','17','32','190','368','613','80001')))

def pause_for(reason):
    if restriction(reason):
        HALT.set()
        atomic(ROOT/'restriction.json',dict(at=ts(),reason=reason))

def stopped():
    return HALT.is_set() or PAUSE.exists() or (ROOT/'restriction.json').exists()

def send(admin,p,tasks):
    global LAST
    with WRITE:
        time.sleep(max(0.,LAST+30-time.monotonic()))
        require(not stopped(),'not_submitted')
        LAST=time.monotonic()
        try:return assign(admin,p,tasks)
        except Failure as e:
            pause_for(str(e))
            raise

def verify_pilots():
    for p in PILOTS:
        r=read(RECEIPTS/(p+'.json'))
        require(r['page']==p and r['system_user']==USER and r['confirmed'] and
            r['observed']==['MODERATE'] and r['probe']['read_ok'],'pilot_invalid')

def process(p,kind,creds,allowed,live):
    if stopped():return 'not_started'
    if not hasattr(LOCAL,'clients'):
        LOCAL.clients={k:Graph(v[2]) for k,v in creds.items()}
    try:
        with closing(source(BASE/'fb'/'events.sqlite3')) as d:
            r=one(LOCAL.clients,p,d,live,allowed,False,preferred=kind,send=send)
        pause_for(r.get('result',''))
        pause_for(r.get('probe',{}).get('error',''))
        status=('read_ok' if r.get('probe',{}).get('read_ok') else
                'granted_unread' if r.get('confirmed') else 'unverified')
        error='' if status=='read_ok' else r.get('probe',{}).get('error') or r.get('result','')
    except Failure as e:
        status='check_failed';error=str(e);pause_for(error)
    except Exception as e:
        status='check_failed';error=type(e).__name__
    atomic(REASONS/(p+'.json'),dict(page=p,at=ts(),status=status,error=error))
    return status

def run():
    require(not (ROOT/'schedule.json').exists(),'scheduled_queue')
    allowed=scope()
    verify_pilots()
    require(not stopped(),'paused')
    live=inventory()[0]
    REASONS.mkdir(mode=0o700,exist_ok=True)
    kinds={}
    for key in ('owned_pages','client_pages'):
        group=read(ROOT/(key+'.json'))
        require(group['state']=='complete','listing')
        for p in group['matched']:
            require(p in allowed and p not in kinds,'catalog_mismatch')
            kinds[p]=key
    require(set(PILOTS)<=set(kinds),'scope')
    creds=fetch()
    with ThreadPoolExecutor(3) as pool:
        for _,client in pool.map(validate,creds.items()):client.c.close()
    # Newly accessible Pages stay out of scope. Recheck actual ownership before every grant.
    atomic(ROOT/'plan.json',dict(at=ts(),revision=Path(__file__).resolve().parent.name,
        business=BM,system_user=USER,assets=kinds,outside=sorted(allowed-set(kinds))))
    with closing(source(env["FB_AUTO_POST_DB_PATH"])) as data:
        published=Counter()
        for table in ('fb_auto_task','fb_video_task'):
            for p,n in data.execute("select page_id,count(*) from "+table+" where status='published' group by 1"):
                published[str(p)]+=n
    targets=iter(sorted((p for p in kinds if not (RECEIPTS/(p+'.json')).exists()),key=lambda p:(-published[p],p))[:20])
    counts=Counter()
    with ThreadPoolExecutor(CONCURRENCY) as pool:
        jobs=set()
        while True:
            while len(jobs)<CONCURRENCY and not stopped():
                p=next(targets,None)
                if p is None:break
                jobs.add(pool.submit(process,p,kinds[p],creds,allowed,live))
            if not jobs:break
            done,jobs=wait(jobs,return_when=FIRST_COMPLETED)
            for j in done:counts[j.result()]+=1
            atomic(ROOT/'progress.json',dict(at=ts(),done=counts,running=len(jobs),paused=stopped()))
    print(json.dumps(dict(done=counts,paused=stopped())),flush=True)

if __name__=='__main__':
    try:
        with lock():run()
    except Failure as e:print('stop',str(e));sys.exit(1)
    except Exception as e:print('stop',type(e).__name__);sys.exit(1)
