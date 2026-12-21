"""Persistent per-platform receipts. One worker per platform, one job at a time per account."""
import datetime as dt
import hashlib
import json
import os
import re
import sqlite3
import time
from pathlib import Path
from urllib.parse import urlsplit
from dataclasses import dataclass

import requests
from rules import allowed, domains

BASE = Path(os.environ.get("WATCH_ROOT","/mnt/data-disk/comment-watch"))
POLICY = BASE/"policy"/"rules.json"
LANES = ("fb","youtube","tt","x")
env = os.environ
clock = time.time

def atomic(path, data):
    p = path.with_suffix(".tmp")
    with open(p, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
        f.flush()
        os.fsync(f.fileno())
    p.chmod(0o640)
    os.replace(p, path)

def policy():
    p = json.loads(POLICY.read_text("utf8"))
    if not p.get("start") or not isinstance(p.get("domains"),list):
        raise ValueError("policy unavailable")
    return p

def timestamp(x):
    if isinstance(x,(int,float)) or str(x).isdecimal():
        n = int(x)
        return n//1000 if n > 100000000000 else n
    value=re.sub(r"([+-]\d\d)(\d\d)$",r"\1:\2",str(x).replace("Z","+00:00"))
    t = dt.datetime.fromisoformat(value)
    if t.tzinfo is None:
        raise ValueError("timezone")
    return int(t.timestamp())

def source(path):
    db = sqlite3.connect("file:"+str(path)+"?mode=ro",uri=True,timeout=5)
    db.execute("pragma query_only=on")
    db.row_factory=sqlite3.Row
    return db

def ledger(lane):
    db=sqlite3.connect(str(BASE/lane/"events.sqlite3"),timeout=12,isolation_level=None)
    db.row_factory=sqlite3.Row
    db.execute("pragma busy_timeout=12000")
    return db

def setup(lane):
    db=ledger(lane)
    db.executescript("""
        pragma journal_mode=WAL;
        create table if not exists accounts(id text primary key, last integer, ok integer,
            status text, position text, scanned integer default 0, eligible integer default 0);
        create table if not exists events(account text, cid text, parent text, post text, published integer,
            domain text, fingerprint text, state text, reason text, updated integer, check_at integer,
            version integer, primary key(account,cid));
        create index if not exists due on events(account,state,check_at);
        create index if not exists activity on events(updated);
    """)
    return db

class Fault(Exception):
    """Only stable codes, never platform text, URLs, headers, or credential data."""
    def __init__(self, code, uncertain=False):
        self.code = str(code)[:92] if re.fullmatch("[a-zA-Z0-9:_.-]+",str(code)) else "api_error"
        self.uncertain = uncertain
        super().__init__(self.code)

def reason(e):
    return e.code if isinstance(e,Fault) else type(e).__name__

@dataclass
class Comment:
    id: str
    when: int
    text: str
    post: str
    parent: str=""
    hidden: bool=False
    extra: tuple=()

    def blocked(self, names):
        hosts=domains(self.text)
        for v in self.extra:
            hosts.update(domains(v))
        return sorted(h for h in hosts if not allowed(h,names))

    def key(self):
        return hashlib.sha256(json.dumps([self.text,self.extra,self.when],ensure_ascii=False).encode()).hexdigest()

class Monitor:
    def __init__(self,lane,account,config,dry=False):
        self.lane,self.account,self.config,self.dry=lane,str(account),config,dry
        self.db=ledger(lane)
        self.client=requests.Session()
        self.client.trust_env=False
        self.now=int(clock())
        self.checked=self.eligible=0
        self.start=config["start"]
        row=self.db.execute("select position from accounts where id=?",(self.account,)).fetchone()
        self.pos=json.loads(row[0]) if row else {}
        self.err=""

    def request(self,url,method="GET",**opts):
        write=method!="GET"
        try:
            r=self.client.request(method,url,timeout=(5,18),allow_redirects=False,**opts)
            j={} if r.status_code==204 else r.json()
            if not isinstance(j,dict):
                raise ValueError("invalid json")
        except (ValueError,requests.RequestException) as e:
            raise Fault(type(e).__name__,write) from None
        if not 200<=r.status_code<300 or j.get("error") or j.get("code") not in (None,0):
            e=j.get("error") or {}
            e=e if isinstance(e,dict) else {}
            detail=(e.get("errors") or [{}])[0].get("reason") or e.get("code") or j.get("code") or "api"
            raise Fault(f"http_{r.status_code}:{detail}",write and (r.status_code>=500 or r.status_code in (408,202)))
        return j

    def in_window(self,c):
        return self.config["start"]<=c.when<=clock()+120

    def visit(self,c):
        self.checked+=1
        if not c.id or c.hidden or not self.in_window(c):
            return
        self.eligible+=1
        if not c.blocked(self.config["domains"]) or self.dry:
            return
        key=(self.account,c.id)
        previous=self.db.execute("select state,check_at from events where account=? and cid=?",key).fetchone()
        if previous and (previous[0] in ("verified","accepted","pending") or previous[1]>clock()):
            return
        try:
            current=self.lookup(c)
            if current is None:
                raise Fault("not_visible")
        except Exception as e:
            self.err=reason(e)
            self.save(c,"failed",reason(e),900)
            return
        # A storage failure after submit must leave the durable pending record intact.
        self.apply(current)

    def save(self,c,state,error="",delay=0,blocked=None):
        bad=blocked or c.blocked(self.config["domains"])
        self.db.execute("insert or replace into events values (?,?,?,?,?,?,?,?,?,?,?,?)",
            (self.account,c.id,c.parent,c.post,c.when,", ".join(bad)[:512],c.key(),state,error,
             int(clock()),int(clock())+delay,self.config["version"]))

    def apply(self,c):
        self.config=policy()
        if not c.id or c.hidden or not self.in_window(c) or self.dry:
            return
        bad=c.blocked(self.config["domains"])
        if not bad:
            return
        # This durable write precedes the network request. Never replay an ambiguous attempt.
        if not self.reserve(c,bad):return
        try:
            result=self.hide(c)
        except Exception as e:
            ambiguous=not isinstance(e,Fault) or e.uncertain
            self.save(c,"pending" if ambiguous else "failed",reason(e),900,bad)
            self.err=reason(e)
            return
        if result=="verified":
            self.save(c,"verified","",0,bad)
            return
        self.save(c,"accepted" if result=="accepted" else "pending","readback",240,bad)
        try:
            if self.confirm(c):
                self.save(c,"verified","",0,bad)
        except Exception as e:
            self.err=reason(e)

    def reserve(self,c,bad):
        now=int(clock())
        q=self.db.execute("""insert into events values(?,?,?,?,?,?,?,?,?,?,?,?)
            on conflict(account,cid) do update set state='pending',reason='awaiting_receipt',
            check_at=excluded.check_at,updated=excluded.updated,version=excluded.version,
            domain=excluded.domain,fingerprint=excluded.fingerprint where events.state in ('failed','skipped')""",
            (self.account,c.id,c.parent,c.post,c.when,", ".join(bad)[:512],c.key(),
            "pending","awaiting_receipt",now,now+120,self.config["version"]))
        return q.rowcount==1

    def confirm(self,c):
        fresh=self.lookup(c)
        return fresh is not None and fresh.hidden

    def reconcile(self):
        rows=self.db.execute("""select * from events where account=? and state in
            ('failed','pending','accepted') and check_at<=? order by check_at limit 20""",
            (self.account,self.now)).fetchall()
        for row in rows:
            c=Comment(row['cid'],row['published'],"",row['post'],row['parent'])
            key=(self.account,c.id)
            self.db.execute("update events set check_at=? where account=? and cid=?",(self.now+1800,*key))
            try:
                if row["state"]!="failed":
                    if self.confirm(c):
                        self.db.execute("update events set state='verified',reason='',updated=? where account=? and cid=?",(self.now,*key))
                    continue
                fresh=self.lookup(c)
                if not fresh:continue
                if fresh.hidden or not fresh.blocked(policy()["domains"]):
                    self.db.execute("update events set state='skipped',reason='already_handled_or_allowed',updated=? where account=? and cid=?",(self.now,*key))
                else:self.apply(fresh)
            except Exception as e:
                self.err=reason(e)

    def process(self):
        try:
            self.login()
            if not self.dry:self.reconcile()
            self.scan()
        except Exception as e:
            self.err=reason(e)
        finally:
            self.client.close()
        t=int(clock())
        if not self.dry:
            self.db.execute("""insert into accounts values(?,?,?,?,?,?,?) on conflict(id) do update set
                last=excluded.last,ok=coalesce(excluded.ok,accounts.ok),status=excluded.status,
                position=excluded.position,scanned=accounts.scanned+excluded.scanned,
                eligible=accounts.eligible+excluded.eligible""",
                (self.account,t,None if self.err else t,self.err or "ok",json.dumps(self.pos),self.checked,self.eligible))
        self.db.close()
        return {"account": self.account,"error":self.err,"records":self.checked,"recent":self.eligible}
