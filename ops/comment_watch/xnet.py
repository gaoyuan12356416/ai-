import json
from datetime import datetime, timezone
import os
import re
import sys
from urllib.parse import urlsplit
from engine import Monitor,Comment,Fault,source,env,clock,timestamp,reason

MOD="tweet.moderate.write"
API="https://api.x.com/2/"
FIELDS="author_id,conversation_id,in_reply_to_user_id,entities,referenced_tweets,created_at,note_tweet"

def iso(value):
    return datetime.fromtimestamp(value,timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

def inventory():
    with source(env["X_ACCOUNTS_DB"]) as db:
        rows=db.execute("""select id,x_user_id,scopes_json from x_authorized_account
            where deleted_at='' and status='active' and publish_approved=1""").fetchall()
    ready={str(r[0]):r[1] for r in rows if MOD in json.loads(r[2])}
    return ready,len(rows)-len(ready)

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

class X(Monitor):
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
        if self.request(API+"users/me")["data"]["id"]!=self.info:raise Fault("identity")

    def login(self):
        self.preflight()
        with self.grant() as (account,token):self.verify(account,token)

    def lookup(self,c):
        if not c.id.isdecimal() or not c.post.isdecimal():raise Fault("bad_id")
        data=self.request(API+"tweets",params={"ids":c.id+","+c.post,"tweet.fields":FIELDS})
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
        if self.now-self.start<12:return
        params={"max_results":100,"tweet.fields":FIELDS,"start_time":self.pos.get("from") or iso(self.start)}
        if self.pos.get("next"):params["pagination_token"]=self.pos["next"]
        try:data=self.request(API+"users/"+self.info+"/mentions",params=params)
        except Fault as e:
            if e.code.startswith("http_400"):self.pos.pop("next",None);self.pos.pop("from",None)
            raise
        for t in data.get("data",[]):
            try:
                c=parse(t)
                if c.parent and c.blocked(self.config["domains"]):
                    # Mentions in another account's conversation do not belong to us.
                    if t.get("in_reply_to_user_id")!=self.info:
                        with source(env["X_ACCOUNTS_DB"]) as db:
                            if not db.execute("select 1 from x_post_publish_log where account_id=? and x_post_id=? and status='published'",(self.account,c.post)).fetchone():continue
                    self.visit(c)
                elif c.parent:self.visit(c)
            except Exception as e:self.err=reason(e)
        self.pos['next']=data.get('meta',{}).get('next_token')
        self.pos['from']=params['start_time'] if self.pos["next"] else iso(max(self.start,self.now-180))
        # Sweep ledger conversations too. Nested replies may omit the original author's mention.
        with source(env["X_ACCOUNTS_DB"]) as db:
            rows=db.execute("""select id,x_post_id from x_post_publish_log where account_id=? and status='published'
                and id>? and x_post_id<>'' order by id limit 11""",(self.account,self.pos.get('root',0))).fetchall()
        if not rows:
            self.pos.update(root=0,query_next=None,query_since=None)
            return
        roots=[r[1] for r in rows if r[1].isdecimal()]
        if not roots: return
        begin=self.pos.setdefault('pass_start',self.now)
        q={"query":"("+" OR ".join("conversation_id:"+rid for rid in roots)+") is:reply has:links",
           "start_time":iso(max(self.start,self.now-604600,self.pos.get("since",0))),
           "max_results":100,"tweet.fields":FIELDS,"next_token":self.pos.get("query_next")}
        try:
            j=self.request(API+"tweets/search/recent",params=q)
        except Fault as e:
            if e.code.startswith("http_400"):self.pos["query_next"]=None
            raise
        for t in j.get("data",[]):
            if t.get("conversation_id") in roots and any(x.get("type")=="replied_to" for x in t.get("referenced_tweets",[])):
                self.visit(parse(t))
        self.pos["query_next"]=j.get("meta",{}).get("next_token")
        if not self.pos["query_next"]:
            self.pos["root"]=rows[-1][0] if len(rows)==11 else 0
            if not self.pos["root"]:
                self.pos['since']=begin-180
                self.pos.pop('pass_start',None)
