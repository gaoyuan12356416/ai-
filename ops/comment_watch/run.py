"""Each lane runs independently with its own OS identity and its own state."""
import concurrent.futures as futures
import json
import os
import signal
import sys
import time
import threading
from collections import Counter
from engine import BASE, LANES, policy, setup, atomic, reason, clock, Fault
import facebook, youtube, xnet, tiktok, review

OPTIONS={
    # Reserve 30 seconds of the 15-minute window for variable API and queue latency.
    "fb": (facebook.inventory,facebook.Facebook,48,870),
    "youtube": (youtube.inventory,youtube.YouTube,2,2700),
    "x": (xnet.inventory,xnet.X,2,1800),
    "tt": (tiktok.inventory,tiktok.TikTok,2,900),
}
stop=threading.Event()

def execute(cls,lane,account,info,dry,video_ids=None):
    try:
        worker=cls(lane,account,policy(),dry)
        if lane=="fb":
            worker.video_ids=info if dry else video_ids
            if not worker.video_ids:raise Fault("missing_ai_receipts")
            if dry:info=None
        worker.info=info
        answer=worker.process()
        if lane=="fb":answer.update(limited=worker.limited,grouped=worker.grouped)
        return answer
    except Exception as e:
        return {"account":account,"error":reason(e)}

class FacebookPace:
    """Limit starts and in-flight requests separately. Drain only on real rate limits."""
    def __init__(self,maximum,now):
        self.maximum=maximum
        self.cap=min(18,maximum)
        self.increase=now+20
        self.last=now
        self.reduced=now-60
        self.credit=8.
        self.hits=0
        self.grouped=0

    def throttle(self,now):
        self.hits+=1
        if now-self.reduced>=30:
            self.cap=max(2,self.cap//2)
            self.credit=0.
            self.reduced=now
        self.increase=now+90

    def budget(self,now,busy):
        if now>=self.increase:
            self.cap=min(self.maximum,self.cap+8)
            self.increase=now+20
        self.credit=min(8.,self.credit+(now-self.last)*min(10.,self.cap/3))
        self.last=now
        return max(0,min(self.cap-busy,int(self.credit)))

class PageBatches:
    """Fill read-only batches independently of individual workers finishing."""
    def __init__(self):
        self.pending={}

    def take(self,pool,items,due,running,now,slots):
        for x,(f,t) in list(self.pending.items()):
            if x not in items or (f.done() and now-t>60):self.pending.pop(x)
        # Prepare the next group a few seconds ahead. Dispatch only after it is due.
        size=facebook.FETCH_SIZE
        if len(self.pending)<=size:
            ready=sorted((x for x in items if x not in running and x not in self.pending
                          and due.get(x,0)<=now+15),key=lambda x:due.get(x,0))[:size]
            if ready and (len(ready)==size or due.get(ready[0],0)<=now+6):
                fetch=pool.submit(facebook.scan_credentials,ready)
                self.pending.update((x,(fetch,now)) for x in ready)
        batch=[x for x,(f,t) in self.pending.items() if f.done() and due.get(x,0)<=now][:slots]
        return {x:self.pending.pop(x)[0] for x in batch}

def next_due(lane,period,started,finished,error):
    if lane=="fb":
        if error=="readonly_source":return finished+60
        return max(finished+1,started+period)
    return finished+(min(period,900) if error else period)

def status(lane,db,items,waiting,global_error,running,pace=None):
    rows=[r for r in db.execute("select id,last,ok,status,scanned,eligible,position from accounts") if r["id"] in items]
    rows=[r for r in rows if json.loads(r["position"]).get("scope")=="ai"]
    errors=Counter(t["status"] for t in rows if t["status"]!="ok")
    latest=[dict(r) for r in db.execute("""select account,cid,post,domain,state,reason,updated,published
                 from events order by updated desc limit 50""")]
    counts=dict(db.execute("select state,count(*) from events group by state"))
    now=int(clock())
    detail={}
    if lane!="fb" and hasattr(items,"waiting_posts"):
        positions=[json.loads(r["position"]) for r in rows]
        detail["ai_scope"]=dict(posts=sum(len(t.posts) for t in items.values()),
            waiting_posts=items.waiting_posts,unresolved=items.unresolved,
            resolved=sum(p.get("resolved_posts",0) for p in positions),
            checked=sum(p.get("ai_checked",0) for p in positions),
            disabled=sum(p.get("disabled",0) for p in positions))
    if pace:
        detail["ai_scope"]=dict(receipts=sum(map(len,items.values())),
            posts=sum(json.loads(r["position"]).get("ai_posts",0) for r in rows))
        rescans=[json.loads(r["position"]) for r in rows if '"rescan_done"' in r['position']]
        detail["ai_scope"].update(rescanned=len(rescans),rescan_posts=sum(p["rescan_posts"] for p in rescans),
            rescan_comments=sum(p["rescan_comments"] for p in rescans))
        detail["cycle"]=dict(period=OPTIONS[lane][3],cap=pace.cap,maximum=pace.maximum,limits=pace.hits,grouped=pace.grouped,
            checked=sum(t["last"]>=now-900 for t in rows),
            successful=sum((t["ok"] or 0)>=now-900 for t in rows),
            oldest=min((t["last"] for t in rows),default=0))
        try:
            grant=json.loads((BASE/lane/"grant913.json").read_text("utf8"))
            if isinstance(grant.get("counts"),dict):detail["grant913"]=grant
        except (ValueError,OSError,AttributeError):pass
    atomic(BASE/lane/"summary.json",dict(heartbeat=now,accounts=len(items),waiting=waiting,**detail,
        visited=len(rows),ok=len(rows)-sum(errors.values()),scanned=sum(t["scanned"] for t in rows),
        recent=sum(t["eligible"] for t in rows),last=max([t["last"] for t in rows] or [0]),
        errors=dict(errors.most_common(12)),fault=global_error,rows=latest,totals=counts,running=running,
        problems=[{"account":t["id"],"error":t["status"],"at":t["last"]} for t in rows if t["status"]!="ok"][:80]))

def run(lane,dry):
    import fcntl
    inventory,cls,parallel,period=OPTIONS[lane]
    db=setup(lane)
    lock=open(BASE/lane/"worker.lock","a")
    fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    check=publish=review_at=0
    action=None
    running={}
    started={}
    pace=FacebookPace(parallel,time.monotonic()) if lane=="fb" else None
    groups=PageBatches() if pace else None
    items={}
    waiting=0
    due={}
    fault=""
    with futures.ThreadPoolExecutor(max_workers=parallel) as pool, futures.ThreadPoolExecutor(max_workers=2) as loaders:
        while not stop.is_set():
            now=int(clock())
            if now>=check:
                try:
                    config=policy()
                    items,waiting=inventory()
                    check=now+180
                    fault=""
                    for row in db.execute("select id,last,status,position from accounts"):
                        first=row["id"] not in due
                        if row["id"] not in due:
                            due[row["id"]]=row["last"]+(period if row["status"]=="ok" else min(period,900))
                            if not pace and json.loads(row["position"]).get("scope")!="ai":
                                due[row["id"]]=0
                        if pace and row["id"] in items:
                            at=facebook.granted_at(row["id"])
                            if at and (at>row["last"] or (first and at>json.loads(row["position"]).get("rescan_at",0))):
                                due[row["id"]]=0
                    if dry:
                        priority=["873564875837952","1005548559301584","UCu-Ir5fhgdon-ukPYmhWZuA"]
                        ids=sorted(items,key=lambda x:x not in priority)[:2]
                        print(json.dumps(dict(lane=lane,available=len(items),waiting=waiting,
                            checks=[execute(cls,lane,x,items[x],True) for x in ids])))
                        return
                except Exception as e:
                    if dry:raise
                    items={};fault=reason(e);check=now+60
            for account in list(running):
                if not running[account].done():continue
                answer=running.pop(account).result()
                due[account]=next_due(lane,period,started.pop(account),now,answer.get("error"))
                if pace and answer.get("limited"):pace.throttle(time.monotonic())
                if pace and answer.get("grouped"):pace.grouped+=1
                if 'records' not in answer:fault=answer['error']
            slots=pace.budget(time.monotonic(),len(running)) if pace else parallel-len(running)
            if not stop.is_set() and (slots or pace):
                if pace:
                    batch=groups.take(loaders,items,due,running,now,slots)
                    pace.credit-=len(batch)
                else:
                    ready=sorted((x for x in items if x not in running and due.get(x,0)<=now),key=lambda x:due.get(x,0))
                    batch={x:items[x] for x in ready[:slots]}
                for x,info in batch.items():
                    started[x]=now
                    running[x]=pool.submit(execute,cls,lane,x,info,False,items[x] if pace else None)
            if now>=publish:
                status(lane,db,items,waiting,fault,len(running),pace)
                publish=now+15
            if not dry and not stop.is_set() and now>=review_at and (action is None or action.done()):
                review_at=now+2
                if (items or not fault) and review.inbox(lane).is_file():
                    action=loaders.submit(review.process_one,lane,cls,items)
            stop.wait((.18 if running else .5) if pace else (.35 if running else 3))
    status(lane,db,items,waiting,"stopped",0,pace)

if __name__=="__main__":
    signal.signal(signal.SIGTERM,lambda *_:stop.set())
    run(sys.argv[1],"--dry" in sys.argv)
