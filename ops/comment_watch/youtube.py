import sys
from types import SimpleNamespace
import re
from collections import defaultdict
from contextlib import closing
from engine import Comment,Fault,source,env,timestamp,reason
from post_scope import Inventory, ScopedMonitor

def services():
    if "/root/drama_material_service" not in sys.path:
        sys.path.insert(1,"/root/drama_material_service")
    from features.youtube_auto_publish.runtime import readonly_runner
    from features.drama_synthesis.youtube import YouTubeCredentialRepository,YouTubeHTTPClient
    app=SimpleNamespace(MYSQL_PASSWORD=env.get('DRAMA_DB_PASSWORD') or env.get('ADMIN_MAPPING_MYSQL_PASSWORD',''),
        MYSQL_USER=env.get('DRAMA_DB_USER') or env.get('ADMIN_MAPPING_MYSQL_USER',''))
    reader=readonly_runner(app)
    return reader,YouTubeCredentialRepository(reader,schema=env.get('DRAMA_DB_NAME','kunlunads_dev')),YouTubeHTTPClient(timeout=30)

def inventory():
    items=Inventory()
    posts=defaultdict(dict)
    with closing(source(env["DRAMA_JOB_DB_PATH"])) as db:
        db.execute("begin")
        removed={r[0] for r in db.execute("select channel_id from youtube_channel_removal where removed=1")}
        for app,cid,vid in db.execute("""select app_id,channel_id,video_id from drama_youtube_publish
                where status='published' and video_id<>'' order by id desc"""):
            if (cid and cid not in removed and str(app).isdecimal() and
                    re.fullmatch("[A-Za-z0-9_-]{11}",vid)):
                posts[str(app),cid][vid]=None
    if not posts:return items,0
    products=sorted({k[0] for k in posts})
    reader,_,_=services()
    rows=reader("""SELECT ch.app_id,ch.id,ch.channel_id,MAX(a.id) FROM kunlunads_dev.ads_youtube_channels ch
        JOIN kunlunads_dev.ads_youtube_accounts a ON a.channel_id=ch.id
        WHERE ch.channel_status=1 AND ch.app_id IN ("""+",".join(products)+""") AND ch.channel_id<>''
        GROUP BY ch.app_id,ch.id,ch.channel_id""")
    for app,local,cid,aid in rows:
        if (str(app),cid) in posts:
            items.include(cid,(app,local,aid),posts[str(app),cid],True)
    return items,0

def ytcomment(t,video,owner="",first_ids=()):
    sp=t["snippet"]
    # Keep the channel's own top-level promotion. Replies under it are still visited.
    mine=bool(owner and not sp.get("parentId") and
        ((sp.get("authorChannelId") or {}).get("value")==owner or t["id"] in first_ids))
    return Comment(t["id"],timestamp(sp["publishedAt"]),sp.get("textOriginal") or sp.get("textDisplay",""),
        video,sp.get("parentId",""),mine or sp.get("moderationStatus","published")!="published")

class YouTube(ScopedMonitor):
    def parse(self,t,vid):
        return ytcomment(t,vid,self.account,getattr(self,"first_ids",()))

    def authorize(self):
        _,repo,cli=services()
        app,local,aid=self.info
        c=repo.credential(app_id=app,channel_local_id=local,account_id=aid,expected_channel_id=self.account)
        if not c.capabilities["comment_eligible"]:raise Fault("youtube.force-ssl")
        token=cli.refresh_access_token(c)
        cli.verify_channel_identity(token,self.account)
        self.client.headers["Authorization"]="Bearer "+token
        with closing(source(env["DRAMA_JOB_DB_PATH"])) as d:
            self.first_ids={r[0] for r in d.execute("""select comment_id from drama_youtube_publish
                where channel_id=? and status='published' and comment_id<>''""",(self.account,))}

    def api(self,path,method="GET",**p):
        return self.request("https://www.googleapis.com/youtube/v3/"+path,method,params=p)

    def lookup(self,c):
        j=self.api("commentThreads",part="snippet",id=c.parent or c.id,textFormat="plainText")
        if not j.get('items'):return None
        thread=j["items"][0]["snippet"]
        if thread.get("channelId")!=self.account or thread.get("videoId")!=c.post:raise Fault("thread_mismatch")
        t=thread["topLevelComment"]
        if c.parent:
            if t["id"]!=c.parent:raise Fault("parent_mismatch")
            reply=self.api("comments",part="snippet",id=c.id,textFormat="plainText")
            if not reply.get("items"):return None
            t=reply["items"][0]
            if t["snippet"].get("parentId")!=c.parent:raise Fault("parent_mismatch")
        if t["id"]!=c.id:raise Fault("comment_mismatch")
        return self.parse(t,c.post)

    def hide(self,c):
        self.api("comments/setModerationStatus","POST",id=c.id,moderationStatus="heldForReview")
        return "accepted"

    def inspect_comment(self,c,writing=False):
        def read(t):
            sp=t["snippet"]
            if sp.get("channelId")!=self.account or sp.get("parentId","")!=c.parent:raise Fault("thread_mismatch")
            if "videoId" not in sp:
                # Public comments.list responses may omit both video and moderation fields.
                root=c.parent or c.id
                threads=self.api("commentThreads",part="snippet",id=root,textFormat="plainText")
                if not any(s.get("channelId")==self.account and s.get("videoId")==c.post and
                           s["topLevelComment"]["id"]==root for s in (v["snippet"] for v in threads.get("items",[]))):
                    raise Fault("thread_mismatch")
            elif sp["videoId"]!=c.post:raise Fault("thread_mismatch")
            if writing and not sp.get("parentId") and (t["id"] in self.first_ids or
                    (sp.get("authorChannelId") or {}).get("value")==self.account):
                raise Fault("own_first_preserved")
            fresh=ytcomment(t,c.post)
            if sp.get("moderationStatus") in ("published","heldForReview"):return fresh
            if "moderationStatus" not in sp and not writing and self.dry:
                fresh.hidden=None  # Text-only recovery is not proof of visibility.
                return fresh
            if "moderationStatus" not in sp and self.public_readback(fresh):
                fresh.hidden=False
                return fresh
            raise Fault("visibility_unknown")
        try:
            reply=self.api("comments",part="snippet",id=c.id,textFormat="plainText")
        except Fault as e:
            if not e.code.startswith("http_404"):raise
            reply={}
        for t in reply.get("items",[]):
            if t.get("id")==c.id:return read(t)
        held=self.held_item(c)
        if held:return read(held)
        raise Fault("not_visible")

    def public_readback(self,c):
        # An owner may see a non-public comment. Require an independent
        # public read of the same text and identity if no status was supplied.
        items=inventory()[0]
        choices=self.db.execute("select id from accounts where status='ok' and id<>? order by ok desc",(self.account,))
        viewer=next((x[0] for x in choices if x[0] in items),None)
        if not viewer:return False
        other=YouTube("youtube",viewer,self.config,True)
        try:
            other.info=items[viewer]
            other.login()
            result=other.api("comments",part="snippet",id=c.id,textFormat="plainText")
            for item in result.get("items",[]):
                s=item["snippet"]
                if (item.get("id")==c.id and s.get("channelId")==self.account and
                    s.get("videoId",c.post)==c.post and s.get("parentId","")==c.parent and
                    s.get("moderationStatus","published")=="published" and
                    ytcomment(item,c.post).review_key()==c.review_key()):return True
            return False
        finally:
            other.client.close();other.db.close()

    def unhide(self,c):
        self.api("comments/setModerationStatus","POST",id=c.id,moderationStatus="published")

    def confirm(self,c):
        return self.held_item(c) is not None

    def held_item(self,c):
        token=None
        for _ in range(3):
            j=self.api("commentThreads",part="snippet,replies",videoId=c.post,
                moderationStatus="heldForReview",maxResults=100,pageToken=token,textFormat="plainText")
            for th in j.get("items",[]):
                for item in [th["snippet"]["topLevelComment"]]+th.get("replies",{}).get("comments",[]):
                    if item["id"]==c.id and item["snippet"].get("moderationStatus")=="heldForReview":return item
            token=j.get("nextPageToken")
            if not token:break
        return None

    def threads(self,video,token=None):
        if video not in self.valid_posts:raise Fault("outside_ai_scope")
        return self.api("commentThreads",videoId=video,part="snippet,replies",
            maxResults=100,moderationStatus="published",order="time",textFormat="plainText",pageToken=token)

    def live_videos(self):
        # Read only receipt IDs. Batched metadata avoids polling every empty
        # comment section separately on the shared API project.
        counts={}
        for i in range(0,len(self.posts),50):
            ids=self.posts[i:i+50]
            j=self.api("videos",part="snippet,status,statistics",id=",".join(ids),
                fields="items(id,snippet/channelId,status(privacyStatus,uploadStatus),statistics/commentCount)")
            for t in j.get("items",[]):
                status=t.get("status") or {}
                if (t.get("id") in ids and t.get("snippet",{}).get("channelId")==self.account
                        and status.get("uploadStatus")=="processed" and
                        status.get("privacyStatus") in ("public","unlisted")):
                    counts[t["id"]]=t.get("statistics",{}).get("commentCount")
        self.pos["ai_live"]=len(counts)
        self.valid_posts.intersection_update(counts)
        return counts

    def read_item(self,item,vid,parent=""):
        sp=item["snippet"]
        if (sp.get("channelId",self.account)!=self.account or sp.get("videoId",vid)!=vid
                or sp.get("parentId","")!=parent):return
        self.visit(self.parse(item,vid))

    def read_threads(self,j,vid,work,seen):
        for th in j.get("items",[]):
            sp=th["snippet"]
            if sp.get("channelId")!=self.account or sp.get("videoId")!=vid:continue
            root=sp["topLevelComment"]
            key=(root["id"],vid)
            if key in seen:continue
            seen.add(key)
            self.read_item(root,vid)
            replies=th.get("replies",{}).get("comments",[])
            for item in replies:self.read_item(item,vid,root["id"])
            if sp["totalReplyCount"]>len(replies) and key not in work:
                work[key]=None

    def scan(self):
        counts=self.live_videos()
        pages=self.pos.setdefault("threads",{})
        for vid in set(pages)-self.valid_posts:pages.pop(vid)
        work={(p,v):t for p,v,t in self.pos.get("replies",[]) if v in self.valid_posts}
        seen=set()
        # Threads with existing comments must be revisited even if the count
        # is unchanged: replies to an old root can appear on any page.
        empty=[v for v,n in counts.items() if str(n)=="0" and v not in pages]
        order={v:i for i,v in enumerate(self.pos.get("empty",[]))}
        empty.sort(key=lambda v:order.get(v,len(order)))
        batch=(len(empty)+7)//8
        self.pos["empty"]=empty[batch:]+empty[:batch]
        skip=set(empty[batch:])
        self.pos["disabled"]=0
        try:
            for vid in counts:
                if vid in skip:continue
                try:
                    head=self.threads(vid)
                    self.read_threads(head,vid,work,seen)
                    token=pages.get(vid)
                    nxt=head.get("nextPageToken")
                    if token and nxt:
                        more=self.threads(vid,token)
                        self.read_threads(more,vid,work,seen)
                        nxt=more.get("nextPageToken")
                        if nxt==token:raise Fault("thread_cursor")
                    if nxt:pages[vid]=nxt
                    else:pages.pop(vid,None)
                    self.pos["ai_checked"]+=1
                except Exception as e:
                    if "invalidPageToken" in reason(e) or reason(e)=="thread_cursor":pages.pop(vid,None)
                    if "commentsDisabled" in reason(e):
                        self.pos["disabled"]+=1
                        continue
                    self.issue(e)
            for parent,video in list(work)[:5]:
                token=work.pop((parent,video))
                try:
                    j=self.api("comments",parentId=parent,part="snippet",pageToken=token,
                               maxResults=100,textFormat="plainText")
                    for item in j.get("items",[]):self.read_item(item,video,parent)
                    nxt=j.get("nextPageToken")
                    if nxt:
                        if nxt==token:raise Fault("replies_cursor")
                        work[parent,video]=nxt
                except Exception as e:
                    if "404" not in reason(e):work[parent,video]=None
                    self.issue(e)
        finally:
            self.pos["replies"]=[[p,v,t] for (p,v),t in work.items()]
