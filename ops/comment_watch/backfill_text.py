"""Recover text only for the visible history. No scans or moderation writes."""
import sys
from collections import Counter,defaultdict
from contextlib import closing
from engine import ledger,reason
from review import client,inspect,recent
from run import OPTIONS

def recover(db,r,worker):
    c=inspect(worker,r)
    origin="verified" if c.key()==r["fingerprint"] else "readback"
    n=db.execute("""insert or ignore into comment_text
        select account,cid,fingerprint,?,?,? from events where account=? and cid=? and fingerprint=?""",
        (c.body,origin,c.review_key(),r["account"],r["cid"],r["fingerprint"])).rowcount
    return origin if n else "unchanged"

def main(lane,before=None):
    if lane not in ("fb","youtube"):raise ValueError("unsupported")
    inventory,cls,*_=OPTIONS[lane]
    stats=Counter()
    with closing(ledger(lane)) as db:
        rows=recent(db)
        if before:
            rows+=db.execute("""select e.*,t.body from events e left join comment_text t
                using(account,cid,fingerprint) where e.updated<=?
                order by e.updated desc,e.rowid desc limit 50""",(int(before),)).fetchall()
        groups=defaultdict(dict)
        for r in rows:
            if r["body"] is None:groups[r["account"]][r["cid"]]=r
        items=inventory()[0] if groups else {}
        for account,records in groups.items():
            try:
                with client(cls,lane,account,items) as worker:
                    worker.dry=True
                    for r in records.values():
                        try:stats[recover(db,r,worker)]+=1
                        except Exception as exc:stats[reason(exc)]+=1
                        if getattr(worker,"limited",False):break
                    if getattr(worker,"limited",False):break
            except Exception as exc:stats[reason(exc)]+=len(records)
        print(lane,dict(stats),"visible",sum(r["body"] is not None for r in recent(db)),flush=True)

if __name__=="__main__":main(*sys.argv[1:])
