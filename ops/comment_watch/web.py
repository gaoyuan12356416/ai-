import json
import threading
import sqlite3
from contextlib import closing
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from urllib.parse import urlsplit
import requests
import review
from engine import BASE, LANES, POLICY, atomic, policy, clock, source
from rules import allowlist, allowed, domains

LOCK=threading.Lock()

def sweep_status(lane):
    path=BASE/lane/'live-20261221.sqlite3'
    if not path.is_file():return None
    try:
        con=source(path) if path.with_name(path.name+'-wal').exists() else sqlite3.connect('file:'+str(path)+'?mode=ro&immutable=1',uri=True)
        with closing(con) as d:
            counts=dict(d.execute("select status,count(*) from jobs group by status"))
            n,read=d.execute("select count(*),coalesce(sum(records),0) from posts where done=1").fetchone()
            stamp=d.execute("select max(updated) from jobs").fetchone()[0] or 0
            return dict(counts=counts,posts=n,comments=read,updated=stamp)
    except (OSError,sqlite3.Error):return None

def read_status(admin):
    data={}
    for lane in LANES:
        try:
            d=json.loads((BASE/lane/"summary.json").read_text("utf8"))
            if lane in ("fb","youtube"):d["sweep"]=sweep_status(lane)
            if not admin:
                d["problems"]=[];d["rows"]=[]
            else:
                try:d["rows"]=review.admin_rows(lane)
                except (OSError,sqlite3.Error):d["review_error"]=True
            data[lane]=d
        except (OSError,ValueError):
            data[lane]={"fault":"waiting"}
    p=policy()
    if not admin:p.pop("by",None)
    return dict(config=p,lanes=data,admin=admin,now=int(clock()))

def actor(cookie):
    if not cookie:return None
    with requests.Session() as s:
        s.trust_env=False
        r=s.get("http://127.0.0.1:8787/api/ui/topbar",headers={"Cookie":cookie},
            timeout=8,allow_redirects=False)
        payload=r.json()
        u=payload.get("user")
        if r.status_code==200 and payload.get("authenticated") and u and u.get("tenant_key") and u.get("user_id") and u.get("source")!="api_token":
            return u

def update(text,version,user):
    names=allowlist(text)
    with LOCK:
        p=policy()
        if version!=p["version"]:return 409,dict(error="配置刚刚被修改，请刷新后重新编辑。")
        who=str(user.get("name") or user["user_id"])[:80]
        p.update(domains=names,version=version+1,by=who,updated=int(clock()))
        atomic(POLICY,p)
        return 200,dict(config=p)

class Handler(BaseHTTPRequestHandler):
    def log_message(self,*a):pass

    def send(self,status,data):
        raw=json.dumps(data,ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type","application/json; charset=utf-8")
        self.send_header("Content-Length",str(len(raw)))
        self.send_header("Cache-Control","private, no-store")
        self.end_headers()
        self.wfile.write(raw)

    def handle_api(self):
        try:
            u=actor(self.headers.get("Cookie",""))
            if not u:return self.send(401,dict(error="请使用飞书登录。"))
            admin=u["role"]=="admin"
            if not admin and not (u.get("permissions") or {}).get("social_analytics"):
                return self.send(403,dict(error="需要社媒数据报表权限。"))
            path=urlsplit(self.path).path
            if self.command=="GET" and path=="/api/comment-watch/status":
                return self.send(200,read_status(admin))
            if self.command=="POST" and path in ("/api/comment-watch/rules","/api/comment-watch/check","/api/comment-watch/restore"):
                if not admin or self.headers.get("Origin")!="https://ai.yingliangads.com" or self.headers.get("X-Comment-Watch")!="1":
                    return self.send(403,dict(error="仅管理员可在后台执行此操作。"))
                size=int(self.headers.get("Content-Length",0))
                if not 0<size<=65536:return self.send(400,dict(error="请求大小无效。"))
                obj=json.loads(self.rfile.read(size))
                if path.endswith("/restore") and isinstance(obj,dict):
                    with LOCK:result=review.enqueue(obj,u)
                    return self.send(*result)
                if not isinstance(obj,dict) or not isinstance(obj.get("domains"),str):return self.send(400,dict(error="需要域名列表。"))
                try:
                    if path.endswith("/rules"):
                        return self.send(*update(obj["domains"],obj.get("version"),u))
                    names=allowlist(obj["domains"])
                    hosts=sorted(domains(str(obj.get("text",""))[:4000]))
                    return self.send(200,{"hosts":hosts,"blocked":[h for h in hosts if not allowed(h,names)]})
                except ValueError as e:return self.send(400,dict(error=str(e)))
            return self.send(404,{"error":"not_found"})
        except (ValueError,KeyError):self.send(400,{"error":"数据格式错误。"})
        except Exception:self.send(503,{"error":"服务暂不可用，请稍后刷新。"})
    do_GET=do_POST=handle_api

if __name__=="__main__":
    ThreadingHTTPServer(("127.0.0.1",18997),Handler).serve_forever()
