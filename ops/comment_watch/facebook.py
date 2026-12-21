import hashlib
import json
import re
import subprocess
import time
from urllib.parse import urlsplit,parse_qs
from engine import Monitor, Comment, Fault, source, env, clock, timestamp, reason

FIELDS="id,message,created_time,is_hidden,can_hide,attachment,parent"
URL="https://graph.facebook.com/"
FETCH_SIZE=64
# Prefer a page operator that has previously read user content. No token is cached.
PREFERRED={}

def inventory():
    with source(env["FB_AUTO_POST_DB_PATH"]) as db:
        ids=db.execute("""select page_id from fb_auto_task where status='published'
            union select page_id from fb_video_task where status='published'
            union select page_id from fb_video_page where deleted=0
            except select page_id from fb_video_page where deleted<>0
            and page_id not in (select page_id from fb_video_page where deleted=0)""")
        return {str(r[0]):None for r in ids if re.fullmatch("[0-9]{4,28}",str(r[0]))},0

def credentials(page):
    return credentials_many([page])[page]

def credentials_many(pages):
    # One short read-only query per group. Never reuse a token across Pages or rounds.
    if not 1<=len(pages)<=FETCH_SIZE or any(not re.fullmatch("[0-9]{4,28}",p) for p in pages) or env["FB_AUTO_MYSQL_PORT"]!="63350" or env["FB_AUTO_MYSQL_HOST"]!="101.32.56.53":
        raise Fault("source_invalid")
    ids=",".join("'"+p+"'" for p in pages)
    cmd=["/usr/bin/mysql","--protocol=tcp","-h","101.32.56.53","-P","63350","-u",env["FB_AUTO_MYSQL_USER"],
         "-N","-B","--connect-timeout=4","-e",
         "SET SESSION MAX_EXECUTION_TIME=5000; START TRANSACTION READ ONLY; SELECT @@read_only; "
         "SELECT page_id,fb_user_id,HEX(page_access_token) FROM kunlunads_dev.ads_facebook_page_post "
         "WHERE page_id IN ("+ids+") AND status<>1 AND TRIM(page_access_token)<>'' AND fb_user_id<>'' ORDER BY page_id,fb_user_id; COMMIT"]
    for attempt in range(2):
        try:
            p=subprocess.run(cmd,env=dict(env,MYSQL_PWD=env["FB_AUTO_MYSQL_PASSWORD"]),capture_output=True,timeout=24)
            rows=p.stdout.splitlines()
            if not p.returncode and rows[:1]==[b'1']:break
        except subprocess.TimeoutExpired:pass
        if attempt:raise Fault("readonly_source")
        time.sleep(.4)
    result={p:{} for p in pages}
    for line in rows[1:]:
        page,k,v=line.split(b"\t")
        result[page.decode()][hashlib.sha256(k).hexdigest()]=bytes.fromhex(v.decode()).decode()
    return result

def fbcomment(t,post):
    a=t.get("attachment") or {}
    link=a.get("url") if a.get("type") in ("share","link","external_context","external_link","url") else ""
    return Comment(t["id"],timestamp(t["created_time"]),t.get("message",""),post,
        (t.get("parent") or {}).get("id",""),t.get("is_hidden") is True, (link,) if link else ())

class Facebook(Monitor):
    limited=False
    missing_content=False

    def observe(self,response,**kwargs):
        # Only retain signal flags. Do not store API messages or headers.
        if response.status_code==429:self.limited=True
        if response.status_code<400:return
        try:
            error=response.json().get('error') or {}
            code=str(error.get('code'))
            if code in ("4","17","32","613","80001"):self.limited=True
            if code=="10" and "pages_read_user_content" in str(error.get("message","")):
                self.missing_content=True
        except (ValueError,AttributeError,TypeError):pass

    def api(self,path,method="GET",**p):
        if not re.fullmatch(r"me|[0-9_]+(?:/comments|/published_posts|/videos)?",path):raise Fault("invalid_id")
        url=URL+env['FB_GRAPH_API_VERSION']+"/"+path
        if method!="GET":return self.request(url,method,data=p)
        try:return self.request(url,method,params=p)
        except Fault as e:
            # A single retry for transient reads only. Never resubmit any write.
            if self.limited or e.uncertain or e.code not in ("ConnectionError","ReadTimeout","http_500:1"):raise
            time.sleep(.5)
            return self.request(url,method,params=p)

    def login(self):
        batch=getattr(self,"info",None)
        self.creds=batch.result()[self.account] if batch is not None else credentials(self.account)
        self.info=None
        self.client.hooks["response"].append(self.observe)
        self.edge="published_posts"
        self.fields=f"id,comments.filter(stream).order(reverse_chronological).since({self.start-1}).limit(8){{{FIELDS}}}"
        self.after=self.pos.get('after')
        order=sorted(self.creds,key=lambda k:(k!=self.pos.get('operator'),-PREFERRED.get(k,0)))
        last=Fault("no_page_authorization")
        for key in order:
            self.client.headers["Authorization"]="Bearer "+self.creds[key]
            try:
                if self.api("me",fields="id").get("id")!=self.account:raise Fault("page_mismatch")
                self.batch=self.posts(self.after)
                self.pos["operator"]=key
                PREFERRED[key]=min(PREFERRED.get(key,0)+1,1000)
                return
            except Fault as e:
                last=e
                if e.code in ("http_400:100","http_400:33") and self.after:
                    self.pos.pop("after",None)
                    raise
                if e.code.split(":")[-1] not in ("10","190","200","283","page_mismatch"):
                    raise
                PREFERRED[key]=max(PREFERRED.get(key,0)-1,-1000)
        if self.missing_content:raise Fault("missing_pages_read_user_content")
        raise last

    def posts(self,after=None):
        return self.api(self.account+"/"+self.edge,fields=self.fields,limit=90,**({"after":after} if after else {}))

    def lookup(self,c):
        t=self.api(c.id,fields=FIELDS)
        if t.get("id")!=c.id:raise Fault("comment_mismatch")
        self.can_hide=t.get("can_hide")
        if not t.get("is_hidden") and self.can_hide is False and len(self.creds)<2:raise Fault("cannot_hide")
        return fbcomment(t,c.post)

    def hide(self,c):
        # Only use the exact Page identity selected during read. A permission rejection
        # permits trying another credential; a timeout never does.
        key=self.pos["operator"]
        for candidate in [key]+[k for k in self.creds if k!=key]:
            if candidate!=key:
                self.client.headers["Authorization"]="Bearer "+self.creds[candidate]
                try:
                    if self.api("me",fields="id").get("id")!=self.account:continue
                    fresh=self.lookup(c)
                    if fresh.hidden:
                        self.pos["operator"]=candidate
                        return "verified"
                    if fresh.when!=c.when or fresh.text!=c.text or fresh.blocked(self.config['domains'])!=c.blocked(self.config['domains']):
                        raise Fault("changed")
                except Fault:
                    self.client.headers["Authorization"]="Bearer "+self.creds[key]
                    continue
            if self.can_hide is False:
                self.client.headers["Authorization"]="Bearer "+self.creds[key]
                continue
            try:
                j=self.api(c.id,"POST",is_hidden="true")
                self.pos["operator"]=candidate
                return "accepted" if j.get("success") is True else "pending"
            except Fault as e:
                self.client.headers["Authorization"]="Bearer "+self.creds[key]
                if e.uncertain or e.code.split(":")[-1] not in ("10","190","200","283"):raise
        raise Fault("hide_permission")

    def comments(self,pid,j):
        for _ in range(30):
            for t in j.get("data",[]):
                try:self.visit(fbcomment(t,pid))
                except Exception as e:self.err=reason(e)
            paging=j.get("paging",{})
            if not paging.get("next"):return
            after=paging.get("cursors",{}).get("after")
            if not after:raise Fault("comments_cursor")
            j=self.api(pid+"/comments",fields=FIELDS,filter="stream",order="reverse_chronological",
                since=self.start-1,limit=100,after=after)
        raise Fault("comments_more")

    def scan(self):
        batches=[self.batch]
        if self.after:batches.insert(0,self.posts())
        seen=set()
        for batch in batches:
            for post in batch["data"]:
                if post["id"] in seen:continue
                seen.add(post["id"])
                if post.get("comments"):
                    try:self.comments(post["id"],post["comments"])
                    except Exception as e:self.err=reason(e)
        page=self.batch.get("paging",{})
        self.pos["after"]=page.get("cursors",{}).get("after") if page.get("next") else None
