"""Each lane runs independently with its own OS identity and its own state."""
import concurrent.futures as futures
import fcntl
import json
import os
import signal
import sys
import time
import threading
from collections import Counter
from engine import BASE, LANES, policy, setup, atomic, reason, clock
import facebook, youtube, xnet, tiktok

OPTIONS={
    "fb": (facebook.inventory,facebook.Facebook,6,900),
    "youtube": (youtube.inventory,youtube.YouTube,2,2700),
    "x": (xnet.inventory,xnet.X,2,1800),
    "tt": (tiktok.inventory,tiktok.TikTok,2,900),
}
stop=threading.Event()

def execute(cls,lane,account,info,dry):
    try:
        worker=cls(lane,account,policy(),dry)
        worker.info=info
        return worker.process()
    except Exception as e:
        return {"account":account,"error":reason(e)}

def status(lane,db,items,waiting,global_error,running):
    rows=[r for r in db.execute("select id,last,ok,status,scanned,eligible from accounts") if r["id"] in items]
    errors=Counter(t["status"] for t in rows if t["status"]!="ok")
    latest=[dict(r) for r in db.execute("""select account,cid,post,domain,state,reason,updated,published
                 from events order by updated desc limit 50""")]
    counts=dict(db.execute("select state,count(*) from events group by state"))
    atomic(BASE/lane/"summary.json",dict(heartbeat=int(clock()),accounts=len(items),waiting=waiting,
        visited=len(rows),ok=len(rows)-sum(errors.values()),scanned=sum(t["scanned"] for t in rows),
        recent=sum(t["eligible"] for t in rows),last=max([t["last"] for t in rows] or [0]),
        errors=dict(errors.most_common(12)),fault=global_error,rows=latest,totals=counts,running=running,
        problems=[{"account":t["id"],"error":t["status"],"at":t["last"]} for t in rows if t["status"]!="ok"][:80]))

def run(lane,dry):
    inventory,cls,parallel,period=OPTIONS[lane]
    db=setup(lane)
    lock=open(BASE/lane/"worker.lock","a")
    fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    check=publish=0
    running={}
    items={}
    waiting=0
    due={}
    fault=""
    with futures.ThreadPoolExecutor(max_workers=parallel) as pool:
        while not stop.is_set():
            now=int(clock())
            if now>=check:
                try:
                    config=policy()
                    items,waiting=inventory()
                    check=now+180
                    fault=""
                    for row in db.execute("select id,last,status from accounts"):
                        if row["id"] not in due:
                            due[row["id"]]=row["last"]+(period if row["status"]=="ok" else min(period,900))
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
                due[account]=now+(min(period,900) if answer.get("error") else period)
                if 'records' not in answer:fault=answer['error']
            if len(running)<parallel:
                ready=sorted((x for x in items if x not in running and due.get(x,0)<=now),key=lambda x:due.get(x,0))
                for x in ready[:parallel-len(running)]:
                    running[x]=pool.submit(execute,cls,lane,x,items[x],False)
            if now>=publish:
                status(lane,db,items,waiting,fault,len(running))
                publish=now+15
            stop.wait(0.35 if running else 3)
    status(lane,db,items,waiting,"stopped",0)

if __name__=="__main__":
    signal.signal(signal.SIGTERM,lambda *_:stop.set())
    run(sys.argv[1],"--dry" in sys.argv)
