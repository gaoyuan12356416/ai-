"""Small, GET-only platform sample under the owning worker identity.
Use the regular credential verification path, without touching scan progress.
"""
import sys
import engine
from engine import BASE, policy, source
from run import OPTIONS


def sample(lane):
    inventory,cls,*_=OPTIONS[lane]
    items,waiting=inventory()
    print(lane,dict(ready=len(items),waiting=waiting,posts=sum(len(i.posts) for i in items.values()),
          waiting_posts=items.waiting_posts,unresolved=items.unresolved),flush=True)
    engine.ledger=lambda name:source(BASE/name/"events.sqlite3")
    for account in sorted(items,key=lambda a:-len(items[a].posts))[:2]:
        target=items[account]
        worker=cls(lane,account,policy(),True)
        worker.info=target._replace(posts=target.posts[:12],unresolved=target.unresolved[:1])
        result=worker.process()
        print(lane,dict(error=result["error"],records=result["records"],recent=result["recent"],
              checked=worker.pos.get("ai_checked"),live=worker.pos.get("ai_live")),flush=True)


if __name__=="__main__":
    sample(sys.argv[1])
