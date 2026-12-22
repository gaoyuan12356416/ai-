import json
import sys
from engine import Monitor,Comment,Fault,source,env,clock,timestamp,reason

API="https://business-api.tiktok.com/open_api/v1.3/business/"
NEEDED={"comment.list","comment.list.manage"}

def db():
    return source(env["TT_ACCOUNTS_DATA_DIR"]+"/accounts.sqlite3")

def inventory():
    with db() as con:
        rows=con.execute("""select id,open_id,scopes from accounts where client_id=?
            and disconnected=0 and token is not null""",(env["TT_ACCOUNTS_CLIENT_ID"],)).fetchall()
    ready={r["id"]:r["open_id"] for r in rows if NEEDED.issubset(json.loads(r["scopes"]))}
    return ready,len(rows)-len(ready)

def parse(t,vid):
    return Comment(str(t["comment_id"]),timestamp(t["create_time"]),t.get("text") or "",vid,
        str(t.get("parent_comment_id") or ""),t["status"]!="PUBLIC")

class TikTok(Monitor):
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

    def login(self):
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
        self.video_list="video.list" in json.loads(r["scopes"])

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

    def scan(self):
        videos=self.pos.setdefault("videos",[])
        with db() as con:
            records=con.execute("""select result from channel_publish_receipts where state='published'
                and account_id=? order by updated desc""",(self.account,)).fetchall()
        known=set(videos)
        for row in records:
            for vid in json.loads(row[0]).get("post_ids",[]):
                if str(vid).isdecimal() and str(vid) not in known:
                    videos.append(str(vid));known.add(str(vid))
        if self.video_list:
            try:
                data=self.api("video/list",fields='["item_id","create_time"]',cursor=self.pos.get("cursor"))
                for t in data.get("videos",data.get("video_list",[])):
                    vid=str(t.get("item_id") or t.get("video_id") or t.get("id") or "")
                    if vid.isdecimal() and vid not in known:
                        videos.append(vid);known.add(vid)
                self.pos["cursor"]=data.get("cursor") if data.get("has_more") else None
            except Exception as e:self.err=reason(e)
        elif not videos:raise Fault("no_video_inventory")
        cursors=self.pos.setdefault("comments",{})
        replies=self.pos.setdefault("replies",[])
        for _ in range(min(12,len(videos))):
            vid=videos.pop(0);videos.append(vid)
            try:
                j=self.api("comment/list",video_id=vid,include_replies="true",cursor=cursors.get(vid))
                for t in j["comments"]:
                    self.visit(parse(t,vid))
                    sample=t.get("reply_list") or []
                    for r in sample:self.visit(parse(r,vid))
                    if int(t.get("replies") or 0)>len(sample) and not any(e[1]==str(t["comment_id"]) for e in replies):
                        replies.append([vid,str(t["comment_id"]),None])
                if j.get("has_more"):cursors[vid]=j["cursor"]
                else:cursors.pop(vid,None)
            except Exception as e:
                self.err=reason(e)
                if "40130" in self.err or "429" in self.err:break
                cursors.pop(vid,None)
        for _ in range(min(6,len(replies))):
            vid,parent,cursor=replies.pop(0)
            try:
                j=self.api("comment/reply/list",video_id=vid,comment_id=parent,cursor=cursor)
                for r in j.get("comments") or j.get("replies") or j.get("reply_list") or []:
                    self.visit(parse(r,vid))
                if j.get("has_more"):replies.append([vid,parent,j["cursor"]])
            except Exception as e:
                self.err=reason(e)
                replies.append([vid,parent,None])
