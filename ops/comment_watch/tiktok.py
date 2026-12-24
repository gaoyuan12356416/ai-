import json
import sys
import re
from collections import defaultdict
from contextlib import closing
from engine import Comment,Fault,source,env,clock,timestamp
from post_scope import Inventory, ScopedMonitor

API="https://business-api.tiktok.com/open_api/v1.3/business/"
NEEDED={"comment.list","comment.list.manage"}

def db():
    return source(env["TT_ACCOUNTS_DATA_DIR"]+"/accounts.sqlite3")

def post_ids(data):
    values=data.get("post_ids")
    if not isinstance(values,list):return ()
    return tuple(str(v) for v in values if re.fullmatch("[1-9][0-9]{0,19}",str(v)))

def inventory():
    items=Inventory()
    videos=defaultdict(dict)
    missing=defaultdict(list)
    with closing(db()) as con:
        con.execute("begin")
        for aid,publish_id,result in con.execute("""select c.account_id,c.publish_id,c.result
            from channel_publish_receipts c join accounts a on a.id=c.account_id and a.tenant_key=c.tenant
            where c.state='published' and a.client_id=? and a.disconnected=0 and a.token is not null
            order by c.updated desc""",(env["TT_ACCOUNTS_CLIENT_ID"],)):
            try:data=json.loads(result)
            except (ValueError,TypeError):continue
            if not isinstance(data,dict) or data.get("status")!="PUBLISH_COMPLETE":continue
            ids=post_ids(data)
            if not ids and publish_id:missing[aid].append(publish_id)
            videos[aid].update(dict.fromkeys(ids))
        for aid,openid,scopes in con.execute("""select id,open_id,scopes from accounts where client_id=?
                and disconnected=0 and token is not null""",(env["TT_ACCOUNTS_CLIENT_ID"],)):
            items.include(aid,openid,videos[aid],NEEDED.issubset(json.loads(scopes)),missing[aid])
    return items,items.waiting

def parse(t,vid):
    return Comment(str(t["comment_id"]),timestamp(t["create_time"]),t.get("text") or "",vid,
        str(t.get("parent_comment_id") or ""),t["status"]!="PUBLIC")

class TikTok(ScopedMonitor):
    def row(self):
        with db() as con:
            row=con.execute("""select tenant_key,user_id,access_expires,token,scopes,verified,username
                from accounts where id=? and open_id=? and client_id=? and disconnected=0""",
                (self.account,self.info,env["TT_ACCOUNTS_CLIENT_ID"])).fetchone()
        if not row or not NEEDED.issubset(json.loads(row["scopes"])):raise Fault("reauthorize")
        return row

    def api(self,path,method="GET",**params):
        params["business_id"]=self.info
        kw={"params":params} if method=="GET" else {"json":params}
        return self.request(API+path+"/",method,**kw).get("data") or {}

    def authorize(self):
        from cryptography.fernet import Fernet
        r=self.row()
        if r['access_expires']<clock()+180 or not r['verified']:
            # Let the owning process serialize refresh with upload/disconnect.
            self.request("http://127.0.0.1:18981/internal/verify","POST",
                headers={"Authorization":"Bearer "+env["TT_ACCOUNTS_INTERNAL_TOKEN"]},
                json={"actor":{k:r[k] for k in ("tenant_key","user_id")},"account_id":self.account})
            r=self.row()
        self.grant_blob=r["token"]
        grant=json.loads(Fernet(env["TT_ACCOUNTS_ENCRYPTION_KEY"].encode()).decrypt(r["token"].encode()))
        if grant.get("open_id",self.info)!=self.info or r["access_expires"]<=clock():raise Fault("account_changed")
        self.client.headers["Access-Token"]=grant["access_token"]
        profile=self.api("get",fields='["username","display_name"]')
        if not r["username"] or profile.get("username")!=r["username"]:raise Fault("identity")
        self.resolve_pending()

    def resolve_pending(self):
        # Some successful receipts acquire a public post ID later. Resolve
        # only by that account's original publish ID, never by listing videos.
        resolved=self.pos.setdefault("resolved",{})
        for pid in set(resolved)-set(self.unresolved):resolved.pop(pid)
        for pid in self.unresolved:
            entry=resolved.get(pid)
            if not entry or (not entry[1] and entry[0]<=self.now):
                try:
                    response=self.api("publish/status",publish_id=pid)
                    ids=post_ids(response) if response.get("status")=="PUBLISH_COMPLETE" else ()
                    resolved[pid]=[self.now+3600,ids]
                except Exception as e:
                    self.issue(e)
            self.valid_posts.update(resolved.get(pid,[0,()])[1])
        self.pos["resolved_posts"]=len(self.valid_posts)-len(self.posts)
        self.pos["ai_total"]=len(self.valid_posts)

    def lookup(self,c):
        data=self.api("comment/list",video_id=c.post,comment_ids=json.dumps([c.id]))
        for t in data.get("comments",[]):
            if str(t['comment_id'])==c.id and str(t.get("video_id",c.post))==c.post:
                return parse(t,c.post)
        return None

    def hide(self,c):
        if self.row()["token"]!=self.grant_blob:raise Fault("account_changed")
        self.api("comment/hide","POST",video_id=c.post,comment_id=c.id,action="HIDE")
        return "accepted"

    def inspect_comment(self,c,writing=False):
        data=self.api("comment/list",video_id=c.post,comment_ids=json.dumps([c.id]))
        for t in data.get("comments",[]):
            if str(t['comment_id'])==c.id and str(t.get("video_id",c.post))==c.post:
                if t.get("status") not in ("PUBLIC","HIDDEN"):raise Fault("visibility_unknown")
                return parse(t,c.post)
        raise Fault("not_visible")

    def unhide(self,c):
        if self.row()["token"]!=self.grant_blob:raise Fault("account_changed")
        self.api("comment/hide","POST",video_id=c.post,comment_id=c.id,action="UNHIDE")

    def read_item(self,t,vid,parent=None):
        if str(t.get("video_id",vid))!=vid:return
        if parent is not None:
            if str(t.get("parent_comment_id") or parent)!=parent:return
            t=dict(t,parent_comment_id=parent)
        self.visit(parse(t,vid))

    def scan(self):
        if not self.valid_posts:raise Fault("awaiting_post_id")
        # Preserve a fair rotation, but don't let a stale list or reply cursor
        # reintroduce a post removed from the current publication receipts.
        videos=list(dict.fromkeys(v for v in self.pos.get("videos",[]) if v in self.valid_posts))
        known=set(videos)
        videos.extend(v for v in self.posts if v not in known)
        videos.extend(sorted(self.valid_posts-set(videos)))
        self.pos["videos"]=videos
        cursors=self.pos.setdefault("comments",{})
        for vid in set(cursors)-self.valid_posts:cursors.pop(vid)
        replies=[r for r in self.pos.get("replies",[]) if r[1] in self.valid_posts]
        self.pos["replies"]=replies
        for _ in range(min(12,len(videos))):
            vid=videos.pop(0);videos.append(vid)
            try:
                j=self.api("comment/list",video_id=vid,include_replies="true",cursor=cursors.get(vid))
                for t in j["comments"]:
                    if str(t.get("video_id",vid))!=vid:continue
                    self.read_item(t,vid)
                    pid=str(t["comment_id"])
                    sample=t.get("reply_list") or []
                    for r in sample:self.read_item(r,vid,pid)
                    if int(t.get("replies") or 0)>len(sample) and not any(
                            e[0]==pid and e[1]==vid for e in replies):
                        replies.append([pid,vid,None])
                if j.get("has_more"):
                    if j.get("cursor") in (None,cursors.get(vid)):raise Fault("comments_cursor")
                    cursors[vid]=j["cursor"]
                else:cursors.pop(vid,None)
                self.pos["ai_checked"]+=1
            except Exception as e:
                cursors.pop(vid,None)
                self.issue(e)
        for _ in range(min(6,len(replies))):
            parent,vid,cursor=replies.pop(0)
            try:
                j=self.api("comment/reply/list",video_id=vid,comment_id=parent,cursor=cursor)
                for r in j.get("comments") or j.get("replies") or []:self.read_item(r,vid,parent)
                if j.get("has_more"):
                    if j.get("cursor") in (None,cursor):raise Fault("replies_cursor")
                    replies.append([parent,vid,j["cursor"]])
            except Exception as e:
                replies.append([parent,vid,None])
                self.issue(e)
