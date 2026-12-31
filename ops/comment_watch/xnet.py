import json
from datetime import datetime, timezone
import os
import re
import sys
import threading
import time
from urllib.parse import urlsplit
from collections import defaultdict
from contextlib import closing
from engine import Comment, Fault, source, env, timestamp, reason
from post_scope import Inventory, ScopedMonitor

MOD="tweet.moderate.write"
API="https://api.x.com/2/"
FIELDS="author_id,conversation_id,in_reply_to_user_id,entities,referenced_tweets,created_at,note_tweet"

# 12 conversation IDs fit in 512 characters. Spread the calls from both
# consumers across the app's 450 requests/15 min search allowance.
GROUP=12
_search_lock=threading.Lock()
_next_search=0.

def pace_search():
    global _next_search
    with _search_lock:
        delay=_next_search-time.monotonic()
        if delay>0:time.sleep(delay)
        _next_search=time.monotonic()+2.1

def iso(value):
    return datetime.fromtimestamp(value,timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

def inventory():
    items=Inventory()
    by_account=defaultdict(dict)
    with closing(source(env["X_ACCOUNTS_DB"])) as db:
        db.execute("begin")
        # In a relay job the promoted account only reposted. The source account
        # owns the conversation and is the only one that may moderate it.
        for owner,post in db.execute("""
            select case when q.delivery_mode='premium_relay_repost'
                   then r.relay_account_id else p.account_id end, p.x_post_id
              from x_post_publish_log p join x_post_queue q on q.id=p.queue_id and q.account_id=p.account_id
              left join x_post_repost_ledger r on r.queue_id=q.id
             where p.status='published' and p.unknown_outcome=0 and p.x_post_id<>''
               and (q.delivery_mode='direct' or
                    (q.delivery_mode='premium_relay_repost' and r.status='reposted'
                     and r.target_account_id=p.account_id and r.relay_account_id=q.relay_account_id
                     and r.source_post_id=p.x_post_id and r.source_published_at<>''))
             order by p.id"""):
            if re.fullmatch("[1-9][0-9]{0,19}",post):
                by_account[str(owner)][post]=None
        for account,uid,scopes in db.execute("""select id,x_user_id,scopes_json from x_authorized_account
                where deleted_at='' and status='active' and publish_approved=1"""):
            items.include(account,uid,by_account.get(str(account),()),MOD in json.loads(scopes))
    return items,items.waiting

def parse(t):
    b=t.get('note_tweet') or t
    text=b.get("text","")
    links=[]
    for item in b.get("entities",{}).get("urls",[]):
        short=item.get("url","")
        v=item.get("unwound_url") or item.get("expanded_url") or short
        if short:text=text.replace(short," ")
        # X adds its own photo/video URLs, not external links written by the commenter.
        u=urlsplit(v)
        if item.get("media_key") or (u.hostname in ("x.com","twitter.com") and
                re.search("/status/"+re.escape(t["id"])+"/(?:photo|video)/[0-9]+",u.path)):
            continue
        links.append(v)
    return Comment(t["id"],timestamp(t["created_at"]),text,t["conversation_id"],
        next((k["id"] for k in t.get("referenced_tweets",[]) if k["type"]=="replied_to"),""),False,tuple(links),b.get("text",""))

class X(ScopedMonitor):
    def read(self,path,**opts):
        # Retry an interrupted GET once. Use the same cursor, time window and
        # app-wide search budget. Never repeat a preflight POST or moderation PUT.
        for attempt in range(2):
            if path=="tweets/search/recent":pace_search()
            try:return self.request(API+path,**opts)
            except Fault as e:
                if (attempt or e.uncertain or
                        (e.code not in ("ConnectionError","ConnectTimeout","ReadTimeout","ChunkedEncodingError")
                         and not e.code.startswith(("http_500:","http_502:","http_503:","http_504:")))):
                    raise
                time.sleep(1)

    def preflight(self):
        if os.geteuid()==0:raise Fault("service_identity")
        sys.path.insert(1,"/opt/x-post-automation/current") if "/opt/x-post-automation/current" not in sys.path else None
        from features.x_accounts import oauth_service as xo
        self.xo=xo
        addr="http://127.0.0.1:"+env["X_LISTEN_PORT"]+"/internal/posts/auto-template/accounts/"+self.account+"/verify"
        self.request(addr,"POST",headers={"Authorization":"Bearer "+env["X_POST_AUTO_INTERNAL_TOKEN"]},
            json={"only_refresh_required":True,"preserve_transient_status":True,"require_publish_approved":True})

    def grant(self):
        return self.xo.publish_credentials(int(self.account),self.xo.AUTO_TEMPLATE_ACTOR,"all")

    def verify(self,account,token):
        if account.get("x_user_id")!=self.info:raise Fault("account_changed")
        with source(env['X_ACCOUNTS_DB']) as db:
            row=db.execute("select scopes_json from x_authorized_account where id=? and x_user_id=? and status='active' and deleted_at='' and publish_approved=1",(self.account,self.info)).fetchone()
        if not row or MOD not in json.loads(row[0]):raise Fault("reauthorize")
        self.client.headers["Authorization"]="Bearer "+token
        if self.read("users/me")["data"]["id"]!=self.info:raise Fault("identity")

    def authorize(self):
        self.preflight()
        with self.grant() as (account,token):self.verify(account,token)

    def lookup(self,c):
        if not c.id.isdecimal() or not c.post.isdecimal():raise Fault("bad_id")
        data=self.read("tweets",params={"ids":c.id+","+c.post,"tweet.fields":FIELDS})
        rows={i["id"]:i for i in data.get("data",[])}
        if not rows.get(c.id) or not rows.get(c.post):return None
        fresh=parse(rows[c.id])
        if not fresh.parent or fresh.post!=c.post or rows[c.post].get("author_id")!=self.info:
            return None
        return fresh

    def hide(self,c):
        return "verified" if self.set_hidden(c,True) else "pending"

    def set_hidden(self,c,hidden):
        self.preflight()
        with self.grant() as (account,token):
            self.verify(account,token)
            j=self.request(API+"tweets/"+c.id+"/hidden","PUT",json={"hidden":hidden})
            return j.get("data",{}).get("hidden") is hidden

    def inspect_comment(self,c,writing=False):
        fresh=self.lookup(c)
        if not fresh:raise Fault("not_visible")
        # Visibility is unknown on lookup. Only the PUT receipt can confirm it.
        fresh.hidden=None
        return fresh

    def unhide(self,c):
        return self.set_hidden(c,False)

    def confirm(self,c):
        # X does not expose a reliable hidden flag on lookup. Never infer success from absence.
        return False

    def scan(self):
        # The time window is for replies, never for the original post.
        # A short overlap also catches indexing delays. Each group advances
        # independently; an incomplete page keeps its exact query and window.
        if self.now-self.start<12:return
        times=self.pos.setdefault("times",{})
        pending=self.pos.setdefault("pages",{})
        groups=[self.posts[i:i+GROUP] for i in range(0,len(self.posts),GROUP)]
        keys={",".join(g) for g in groups}
        for pid in set(times)-self.valid_posts:times.pop(pid)
        for key in set(pending)-keys:pending.pop(key)
        groups.sort(key=lambda g:min(times.get(p,0) for p in g))
        for group in groups:
            key=",".join(group)
            floor=max(self.start,self.now-604600)
            cursor=pending.get(key)
            if cursor and cursor[0]<floor:
                pending.pop(key)
                cursor=None
            # Leave room for the next page within the rolling search window.
            since,end,token=cursor or (max(floor,self.now-600000,min(times.get(p,0) for p in group)),self.now-11,None)
            if since>=end:continue
            query="("+" OR ".join("conversation_id:"+rid for rid in group)+") is:reply"
            try:
                j=self.read("tweets/search/recent",params={"query":query,
                    "start_time":iso(since),"end_time":iso(end),"max_results":100,
                    "tweet.fields":FIELDS,"next_token":token})
                if j.get("errors"):raise Fault("partial_search")
                for t in j.get("data",[]):
                    if t.get("conversation_id") not in group:continue
                    c=parse(t)
                    if c.parent:self.visit(c)
                nxt=j.get("meta",{}).get("next_token")
                if nxt:
                    if nxt==token:raise Fault("search_cursor")
                    pending[key]=[since,end,nxt]
                else:
                    pending.pop(key,None)
                    for pid in group:times[pid]=max(self.start,end-180)
                    self.pos["ai_checked"]+=len(group)
            except Exception as e:
                if token and reason(e).startswith("http_400"):pending.pop(key,None)
                self.issue(e)
