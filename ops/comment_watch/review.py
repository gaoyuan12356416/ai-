"""Admin-only comment review. Web can enqueue, only the owning lane can act."""
from contextlib import closing, contextmanager
import hashlib
import json
import sqlite3
import engine
from engine import Comment, Fault, LANES, clock, reason, source, ledger, policy

def inbox(lane):
    if lane not in LANES:raise ValueError("unknown lane")
    return engine.POLICY.parent/("restore-"+lane+".sqlite3")

def recent(db,with_cards=False,before=None):
    extra="a.title,a.destination,a.origin as card_origin," if with_cards else ""
    join="""left join fb_cards a on a.account=e.account and a.cid=e.cid
            and a.fingerprint=t.fingerprint""" if with_cards else ""
    cutoff="where e.updated<=?" if before is not None else ""
    return db.execute(f"""select e.*,t.body,t.origin,t.review_key,{extra}
        (select max(id) from restore_log a where a.account=e.account and a.cid=e.cid) as attempt
        from events e left join comment_text t on t.account=e.account and t.cid=e.cid
        and t.fingerprint=e.fingerprint {join} {cutoff} order by e.updated desc,e.rowid desc limit 50""",
        (int(before),) if before is not None else ()).fetchall()

def ticket(row):
    if row["state"]!="verified" or not row["review_key"]:return None
    return hashlib.sha256(json.dumps([row[k] for k in (
        "account","cid","post","parent","fingerprint","review_key","updated","attempt")]).encode()).hexdigest()

def admin_rows(lane):
    with closing(source(engine.BASE/lane/"events.sqlite3")) as db:
        rows=recent(db,with_cards=lane=="fb")
    waiting={}
    if rows and inbox(lane).is_file():
        with closing(source(inbox(lane))) as queue:
            waiting=dict(queue.execute("select ticket,requested from requests where ticket in ("+
                ",".join("?" for r in rows)+")",[ticket(r) for r in rows]))
    result=[]
    for r in rows:
        item={k:r[k] for k in ("account","cid","post","domain","state","reason","updated","published","body","origin")}
        if lane=="fb" and r["card_origin"]:
            item["card"]=dict(title=r["title"],url=r["destination"],origin=r["card_origin"])
        token=ticket(r)
        if token in waiting:
            item.update(state="restoring",reason="queued",updated=waiting[token])
        elif token:
            item["ticket"]=token
        result.append(item)
    return result

def enqueue(obj,user):
    lane=obj.get("lane")
    if lane not in LANES or not all(isinstance(obj.get(k),str) and obj[k] for k in ("account","cid","ticket")):
        return 400,dict(error="缺少评论标识。")
    with closing(source(engine.BASE/lane/"events.sqlite3")) as db:
        if not any(r["account"]==obj["account"] and r["cid"]==obj["cid"] and ticket(r)==obj["ticket"]
                   for r in recent(db)):
            return 409,dict(error="记录已变化，请刷新后核对处置结果。")
    # The web service has no access to platform secrets or writable lane ledgers.
    with closing(sqlite3.connect(str(inbox(lane)),timeout=5)) as db, db:
        db.execute("""create table if not exists requests(id integer primary key, account text,
            cid text,ticket text unique,actor text,requested integer)""")
        db.execute("insert or ignore into requests(account,cid,ticket,actor,requested) values(?,?,?,?,?)",
            (obj["account"],obj["cid"],obj["ticket"],str(user["user_id"]),int(clock())))
    return 202,dict(state="restoring")

def claim(db,lane):
    now=int(clock())
    ready=db.execute("""select * from restore_log where state in ('checking','submitted')
                         and recheck<=? order by recheck,id limit 1""",(now,)).fetchone()
    if ready:return ready
    last=db.execute("select coalesce(max(id),0) from restore_log").fetchone()[0]
    with closing(source(inbox(lane))) as queue:
        req=queue.execute("select * from requests where id>? order by id limit 1",(last,)).fetchone()
    if not req:return
    key=req["account"],req["cid"]
    db.execute("begin immediate")
    with db:
        r=db.execute("""select e.*,t.review_key,(select max(id) from restore_log where account=? and cid=?) as attempt
            from events e join comment_text t using(account,cid,fingerprint)
            where account=? and cid=?""",key+key).fetchone()
        valid=r and ticket(r)==req["ticket"]
        db.execute("insert into restore_log values(?,?,?,?,?,?,?,?,?,?)",
            (req["id"],*key,req["actor"],req["requested"],r["review_key"] if r else "",
             "checking" if valid else "stale","",now,now))
        if not valid:return
        db.execute("update events set state='restoring',reason='checking',updated=? where account=? and cid=?",
                   (now,*key))
    return db.execute("select * from restore_log where id=?",(req["id"],)).fetchone()

def record(db,job,state,detail=""):
    now=int(clock())
    status={"restored":"restored","failed":"verified","submitted":"restoring"}[state]
    db.execute("begin immediate")
    with db:
        db.execute("update restore_log set state=?,detail=?,updated=?,recheck=? where id=?",
                   (state,detail,now,now+300,job["id"]))
        if state=="submitted" and job["state"]=="submitted":return
        if not db.execute("""update events set state=?,reason=?,updated=? where account=? and cid=?
            and state='restoring'""",(status,"restore_"+detail if detail else "",now,
                                      job["account"],job["cid"])).rowcount:
            raise Fault("event_changed")

@contextmanager
def client(cls,lane,account,items):
    if account not in items:raise Fault("reauthorize")
    worker=cls(lane,account,policy())
    try:
        worker.info=items[account]
        getattr(worker,"review_login",worker.login)()
        yield worker
    finally:
        worker.client.close()
        worker.db.close()

def inspect(worker,r,writing=False):
    c=Comment(r["cid"],r["published"],"",r["post"],r["parent"])
    if hasattr(worker,"valid_posts") and c.post not in worker.valid_posts:
        raise Fault("outside_ai_scope")
    fresh=worker.inspect_comment(c,writing)
    if (fresh.id,fresh.when,fresh.post,fresh.parent)!=(c.id,c.when,c.post,c.parent):
        raise Fault("comment_mismatch")
    return fresh

def finish_one(db,job,lane,cls,items):
    submitted=job["state"]=="submitted"
    key=job["account"],job["cid"]
    row=db.execute("select * from events where account=? and cid=? and state='restoring'",key).fetchone()
    if not row:raise Fault("event_changed")
    try:
        if submitted and lane=="x":
            # X has no independent read of a hidden reply flag.
            db.execute("update restore_log set state='unknown',recheck=null where id=?",(job["id"],))
            return
        with client(cls,lane,row["account"],items) as worker:
            fresh=inspect(worker,row,not submitted)
            if fresh.review_key()!=job["review_key"]:raise Fault("changed")
            if fresh.hidden is False:
                return record(db,job,"restored","visible")
            if submitted:
                return record(db,job,"submitted","check")
            # Commit before any network write. After a crash or an ambiguous
            # response, subsequent runs can only perform a visibility read.
            record(db,job,"submitted","check")
            submitted=True
            try:
                receipt=worker.unhide(fresh)
            except Fault as exc:
                if not exc.uncertain:return record(db,job,"failed",exc.code)
                raise
            if receipt is True:
                return record(db,job,"restored","confirmed")
            if lane!="x":
                current=inspect(worker,row)
                if current.hidden is False and current.review_key()==job["review_key"]:
                    return record(db,job,"restored","confirmed")
    except Exception as e:
        return record(db,job,"submitted" if submitted else "failed","check" if submitted else reason(e))

def process_one(lane,cls,items):
    # One consumer per lane under the existing worker lock. No second writer
    # after an unknown result, even if the user reloads or a worker restarts.
    try:
        with closing(ledger(lane)) as db:
            job=claim(db,lane)
            if job:finish_one(db,job,lane,cls,items)
    except Exception as e:
        print("review",lane,reason(e),flush=True)
