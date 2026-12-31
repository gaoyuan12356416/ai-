import hashlib
import json
import re
import subprocess
import threading
import time
import fb_scope
from fb_targets import TARGETS,owner
from urllib.parse import urlsplit,parse_qs
from engine import BASE, Monitor, Comment, Fault, source, env, clock, timestamp, reason

FIELDS="id,message,created_time,is_hidden,can_hide,attachment,parent"
URL="https://graph.facebook.com/"
FETCH_SIZE=64
# Prefer a page operator that has previously read user content. No token is cached.
PREFERRED={}
DELEGATE="122149606988021303"
OP913=hashlib.sha256(DELEGATE.encode()).hexdigest()
RECEIPTS=BASE/"ops"/"fb-913-20261221"/"receipts"

def grant(page):
    if not re.fullmatch("[0-9]{4,28}",page):return None
    try:
        r=json.loads((RECEIPTS/(page+".json")).read_text())
        if (r.get("page")==page and owner(r) and r.get("confirmed") is True and
            "MODERATE" in r.get("observed",[]) and r.get("probe",{}).get("read_ok") is True
            and not r.get("revoked")):
            return owner(r),int(r["verified_at"])
    except (OSError,ValueError,KeyError,TypeError,AttributeError):return None

def granted_at(page):
    return (grant(page) or (None,0))[1]

class Credentials(dict):
    # A system-user token is never an entry in the Page token map.
    delegate=None
    actor=None
    verified_at=0
    group=None

class GrantGroup:
    """One verified operator in one database read. Consume each Page token once."""
    def __init__(self,pages):
        self.pages=tuple(pages)
        self.lock=threading.Lock()
        self.results=None
        self.failure=None

    def page(self,worker,actor):
        with self.lock:
            if self.failure:
                code,limited=self.failure
                worker.limited=limited
                raise Fault(code)
            if self.results is None:
                try:
                    if worker.api("me",fields="id").get("id")!=actor.graph:
                        raise Fault("operator_mismatch")
                    try:
                        self.results=worker.api("",ids=",".join(self.pages),fields="id,access_token")
                    except Fault as e:
                        # An inaccessible Page can invalidate an otherwise valid group.
                        if worker.limited or e.code not in ("http_400:10","http_400:100","http_400:33","http_400:200"):
                            raise
                        self.results={}
                except Fault as e:
                    self.failure=(e.code,worker.limited)
                    raise
            result=self.results.pop(worker.account,None)
        if not isinstance(result,dict) or not result.get("access_token"):
            return worker.api(worker.account,fields="id,access_token")
        worker.grouped=result.get("id")==worker.account
        return result

def scan_credentials(pages):
    # Group only current, confirmed, enabled grants, never other credentials,
    # ad scans, restore requests or subsequent batches.
    batch=credentials_many(pages)
    groups={}
    for page,c in batch.items():
        if c.delegate:
            groups.setdefault((c.actor,c.delegate),[]).append(page)
    for group in groups.values():
        if len(group)<2:continue
        shared=GrantGroup(group)
        for page in group:batch[page].group=shared
    return batch

def inventory():
    return fb_scope.receipts(),0

def credentials(page):
    return credentials_many([page])[page]

def credentials_many(pages,with_grants=True):
    # One short read-only query per group. Never reuse a token across Pages or rounds.
    if not 1<=len(pages)<=FETCH_SIZE or any(not re.fullmatch("[0-9]{4,28}",p) for p in pages) or env["FB_AUTO_MYSQL_PORT"]!="63350" or env["FB_AUTO_MYSQL_HOST"]!="101.32.56.53":
        raise Fault("source_invalid")
    ids=",".join("'"+p+"'" for p in pages)
    granted={p:grant(p) for p in pages} if with_grants else {}
    granted={p:v for p,v in granted.items() if v}
    extra=""
    if granted:
        actors=set(a for a,_ in granted.values())
        filters=" OR ".join(f"(id={TARGETS[a].info} AND user_id={a} AND facebookUserID='{TARGETS[a].graph}')" for a in actors)
        extra=("SELECT concat('op:',user_id),facebookUserID,HEX(accessToken) FROM kunlunads_dev.ads_facebook_info "
               "WHERE ("+filters+") AND TRIM(accessToken)<>''; "
               "SELECT page_id,concat('off:',fb_user_id),'00' FROM kunlunads_dev.ads_facebook_page_post "
               "WHERE page_id IN ("+ids+") AND status=1; ")
    cmd=["/usr/bin/mysql","--protocol=tcp","-h","101.32.56.53","-P","63350","-u",env["FB_AUTO_MYSQL_USER"],
         "-N","-B","--connect-timeout=4","-e",
         "SET SESSION MAX_EXECUTION_TIME=5000; START TRANSACTION READ ONLY; SELECT @@read_only; "
         "SELECT page_id,fb_user_id,HEX(page_access_token) FROM kunlunads_dev.ads_facebook_page_post "
         "WHERE page_id IN ("+ids+") AND status<>1 AND TRIM(page_access_token)<>'' AND fb_user_id<>'' ORDER BY page_id,fb_user_id; "+extra+"COMMIT"]
    for attempt in range(2):
        try:
            p=subprocess.run(cmd,env=dict(env,MYSQL_PWD=env["FB_AUTO_MYSQL_PASSWORD"]),capture_output=True,timeout=24)
            rows=p.stdout.splitlines()
            if not p.returncode and rows[:1]==[b'1']:break
        except subprocess.TimeoutExpired:pass
        if attempt:
            if granted:return credentials_many(pages,False)
            raise Fault("readonly_source")
        time.sleep(.4)
    result={p:Credentials() for p in pages}
    operators={}
    for line in rows[1:]:
        page,k,v=line.split(b"\t")
        if page.startswith(b"op:"):
            a=page[3:].decode()
            if a in TARGETS and k.decode()==TARGETS[a].graph:operators[a]=bytes.fromhex(v.decode()).decode()
            continue
        if k.startswith(b"off:"):
            p=page.decode()
            if p in granted and k[4:].decode()==TARGETS[granted[p][0]].graph:del granted[p]
            continue
        result[page.decode()][hashlib.sha256(k).hexdigest()]=bytes.fromhex(v.decode()).decode()
    for page,(a,at) in granted.items():
        result[page].delegate=operators.get(a)
        result[page].actor=a
        result[page].verified_at=at
    return result

SHARE_TYPES=("share","link","external_context","external_link","url")

def card_destination(link):
    """Decode known redirect parameters locally. Do not follow untrusted URLs."""
    if not isinstance(link,str):return ""
    try:
        for _ in range(5):
            link=link.strip()
            if link.startswith("//"):link="https:"+link
            u=urlsplit(link)
            if u.scheme not in ("http","https") or not u.hostname or u.username is not None:return ""
            host=u.hostname.rstrip(".")
            if host in ("l.facebook.com","lm.facebook.com","l.messenger.com") or (
                host in ("facebook.com","www.facebook.com","m.facebook.com") and u.path=="/l.php"):
                param="u"
            elif host in ("www.youtube.com","youtube.com","m.youtube.com") and u.path.rstrip("/")=="/redirect":
                param="q"
            else:return link
            link=parse_qs(u.query).get(param,[""])[0]
    except (ValueError,UnicodeError):pass
    return ""

def share_card(a):
    if a.get("type") not in SHARE_TYPES:return ()
    target=a.get("target") or {}
    title=a.get("title")
    title=title.strip() if isinstance(title,str) else ""
    destination=card_destination(a.get("url"))
    if not destination and isinstance(target,dict):destination=card_destination(target.get("url"))
    return title,destination

def fbcomment(t,post):
    a=t.get("attachment") or {}
    link=a.get("url") if a.get("type") in SHARE_TYPES else ""
    return Comment(t["id"],timestamp(t["created_time"]),t.get("message",""),post,
        (t.get("parent") or {}).get("id",""),t.get("is_hidden") is True, (link,) if link else (),
        share_card=share_card(a),author_id=str((t.get("from") or {}).get("id") or ""))

class Facebook(Monitor):
    limited=False
    missing_content=False
    grouped=False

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
        if not re.fullmatch(r"me|[0-9_]+(?:/comments)?",path) and not (path=="" and method=="GET" and p.get("ids")):
            raise Fault("invalid_id")
        url=URL+env['FB_GRAPH_API_VERSION']+"/"+path
        if method!="GET":return self.request(url,method,data=p)
        try:return self.request(url,method,params=p)
        except Fault as e:
            # A single retry for transient reads only. Never resubmit any write.
            if self.limited or e.uncertain or e.code not in ("ConnectionError","ReadTimeout","http_500:1"):raise
            time.sleep(.5)
            return self.request(url,method,params=p)

    def resolve_grant(self):
        if not getattr(self.creds,"delegate",None):return False
        actor=TARGETS[self.creds.actor or "913"]
        self.grant_key=hashlib.sha256(actor.graph.encode()).hexdigest()
        self.client.headers["Authorization"]="Bearer "+self.creds.delegate
        self.creds.delegate=None
        try:
            if self.creds.group:
                j=self.creds.group.page(self,actor)
            else:
                if self.api("me",fields="id").get("id")!=actor.graph:return False
                j=self.api(self.account,fields="id,access_token")
            if j.get("id")!=self.account or not j.get("access_token"):return False
            self.creds[self.grant_key]=j['access_token']
            return True
        except Fault:
            if self.limited or not self.creds:raise
            return False
        finally:self.client.headers.pop("Authorization",None)

    def login(self):
        self.pos.pop("after",None)
        self.pos.update(ai_posts=0,scope="ai")
        self.valid_posts=set()
        self.mapped={}
        batch=getattr(self,"info",None)
        self.creds=batch.result()[self.account] if batch is not None else credentials(self.account)
        self.info=None
        self.client.hooks["response"].append(self.observe)
        resolved=self.resolve_grant()
        self.rescan_at=getattr(self.creds,"verified_at",0) if resolved else 0
        if self.rescan_at>self.pos.get("rescan_at",0):self.start=0
        since=f".since({self.start-1})" if self.start else ""
        self.fields=f"id,is_published,comments.filter(stream).order(reverse_chronological){since}.limit(8){{{FIELDS}}}"
        preferred=self.grant_key if resolved else self.pos.get('operator')
        order=sorted(self.creds,key=lambda k:(k!=preferred,-PREFERRED.get(k,0)))
        last=Fault("no_page_authorization")
        for key in order:
            self.client.headers["Authorization"]="Bearer "+self.creds[key]
            try:
                if self.api("me",fields="id").get("id")!=self.account:raise Fault("page_mismatch")
                self.batch=self.posts(0)
                self.pos["operator"]=key
                PREFERRED[key]=min(PREFERRED.get(key,0)+1,1000)
                return
            except Fault as e:
                last=e
                if e.code.split(":")[-1] not in ("10","190","200","283","page_mismatch"):
                    raise
                PREFERRED[key]=max(PREFERRED.get(key,0)-1,-1000)
        if self.missing_content:raise Fault("missing_pages_read_user_content")
        raise last

    def many(self,ids,fields):
        try:return self.api("",ids=",".join(ids),fields=fields)
        except Fault as e:
            if self.limited or e.code not in ("http_400:100","http_400:33","http_400:12"):raise
            if len(ids)==1:return {}
            mid=len(ids)//2
            return {**self.many(ids[:mid],fields),**self.many(ids[mid:],fields)}

    def posts(self,offset):
        ids=self.video_ids
        while offset<len(ids):
            if offset not in self.mapped:
                self.mapped[offset]=fb_scope.post_ids(self.account,ids[offset:offset+fb_scope.CHUNK],self.many)
            wanted=self.mapped[offset]
            offset+=fb_scope.CHUNK
            if not wanted:continue
            rows=self.many(wanted,self.fields)
            data=[rows[p] for p in wanted if (rows.get(p) or {}).get('id')==p
                  and rows[p].get('is_published') is True]
            if data:return dict(data=data,offset=offset)
        return dict(data=[],offset=offset)

    def batches(self):
        batch=self.batch
        while batch["data"]:
            for t in batch["data"]:
                pid=t["id"]
                if pid in self.valid_posts:continue
                self.valid_posts.add(pid)
                self.pos["ai_posts"]=len(self.valid_posts)
                yield t
            if batch["offset"]>=len(self.video_ids):break
            batch=self.posts(batch["offset"])

    def review_login(self):
        # No cursor advance or post scan for a single comment.
        self.client.hooks["response"].append(self.observe)
        self.creds=credentials(self.account)
        self.preferred=self.grant_key if self.resolve_grant() else self.pos.get("operator")

    def inspect_comment(self,c,writing=False):
        if not c.post.startswith(self.account+"_"):raise Fault("post_mismatch")
        last=Fault("no_page_authorization")
        for key in sorted(self.creds,key=lambda k:k!=self.preferred):
            self.client.headers["Authorization"]="Bearer "+self.creds[key]
            try:
                if self.api("me",fields="id").get("id")!=self.account:raise Fault("page_mismatch")
                t=self.api(c.id,fields=FIELDS)
                if t.get("id")!=c.id:raise Fault("comment_mismatch")
                if type(t.get("is_hidden"))!=bool:raise Fault("visibility_unknown")
                if writing and t["is_hidden"] and t.get("can_hide") is False:
                    raise Fault("hide_permission")
                self.preferred=key
                return fbcomment(t,c.post)
            except Fault as e:
                if self.limited:raise
                last=e
        raise last

    def unhide(self,c):
        self.api(c.id,"POST",is_hidden="false")

    def lookup(self,c):
        # Request the author only on the existing per-candidate read. The
        # parent author and the post owner do not identify a reply's author.
        t=self.api(c.id,fields=FIELDS+",from{id}")
        if t.get("id")!=c.id:raise Fault("comment_mismatch")
        self.can_hide=t.get("can_hide")
        fresh=fbcomment(t,c.post)
        if not fresh.hidden and self.can_hide is False and len(self.creds)<2 and not self.owner_state(fresh):
            raise Fault("cannot_hide")
        return fresh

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
                    # A second credential can reveal an author omitted on the first read.
                    owner=self.owner_state(fresh)
                    if owner:
                        self.client.headers["Authorization"]="Bearer "+self.creds[key]
                        return owner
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

    def in_window(self,c):
        if not self.start and getattr(self,"rescan_at",0):return 0<c.when<=clock()+120
        return super().in_window(c)

    def comments(self,pid,j):
        seen=set()
        while True:
            for t in j.get("data",[]):
                try:self.visit(fbcomment(t,pid))
                except Exception as e:self.err=reason(e)
            paging=j.get("paging",{})
            if not paging.get("next"):return
            after=paging.get("cursors",{}).get("after")
            if not after or after in seen:raise Fault("comments_cursor")
            seen.add(after)
            if self.start and len(seen)>=30:raise Fault("comments_more")
            j=self.api(pid+"/comments",fields=FIELDS,filter="stream",order="reverse_chronological",
                limit=100,after=after,**({"since":self.start-1} if self.start else {}))

    def scan(self):
        for post in self.batches():
            if post.get("comments"):
                try:self.comments(post["id"],post["comments"])
                except Exception as e:self.err=reason(e)
            if self.limited:raise Fault("limited")
        if not self.valid_posts:self.err="no_live_ai_post"
        if not self.err and getattr(self,"rescan_at",0) and not self.start:
            self.pos.update(rescan_at=self.rescan_at,rescan_done=int(clock()),rescan_posts=len(self.valid_posts),
                            rescan_comments=self.checked,rescan_actor=self.creds.actor)
