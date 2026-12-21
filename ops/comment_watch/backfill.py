"""One-time sweep on managed public posts. Never alters the daily start or account cursors."""
import sys,threading,signal,sqlite3,re
from collections import Counter
from concurrent.futures import ThreadPoolExecutor,wait,FIRST_COMPLETED
from pathlib import Path
import engine,facebook,youtube
from engine import BASE,Fault,clock,source,reason,policy
from facebook import Facebook,FIELDS,fbcomment
from youtube import YouTube

stop=threading.Event()
RUN="live-20261221"
def state(lane):
    con=sqlite3.connect(str(BASE/lane/(RUN+'.sqlite3')),timeout=35,isolation_level=None)
    con.row_factory=sqlite3.Row
    con.execute("pragma synchronous=NORMAL")
    return con

def init(lane):
    d=state(lane)
    d.executescript("""
      pragma journal_mode=WAL;
      create table if not exists meta(start integer primary key, version integer);
      create table if not exists jobs(id text primary key, priority integer, status text, tries integer, updated integer, cursor text, error text);
      create table if not exists posts(account text,id text,records integer,done integer,primary key(account,id)) without rowid;
      create table if not exists pages(account text,id text,primary key(account,id)) without rowid;
      create table if not exists issues(account text,object text,reason text,primary key(account,object)) without rowid;
      create table if not exists hits(account text,cid text,post text,domain text,primary key(account,cid)) without rowid;
      create table if not exists counters(account text primary key, seen integer, links integer);
      create table if not exists fb_receipts(account text,video text,post text,primary key(account,video)) without rowid;
    """)
    return d

class Halt(Exception): pass
def checkpoint():
    if stop.is_set():raise Halt()

def seed(d,lane,items):
    if d.execute("select count(*) from meta").fetchone()[0]:return
    rank=Counter()
    d.execute("begin")
    if lane=='fb':
        # Recent observations help prioritize busy posts but do not establish liveness.
        with source(engine.env['FB_AUTO_POST_DB_PATH']) as src:
            for table in ('fb_auto_task','fb_video_task'):
                d.executemany("insert or ignore into fb_receipts values(?,?,'')",
                    ((str(a),str(v)) for a,v in src.execute("select page_id,graph_post_id from "+table+" where status='published'") if str(a) in items and str(v).isdecimal()))
        store=Path('/mnt/data-disk/social-material-effects/facebook.sqlite3')
        if store.exists():
            with source(store) as src:
                for a,v,url,n in src.execute("select account_id,post_id,post_url,comments from posts"):
                    if a not in items:continue
                    rank[a]+=int(n or 0)
                    vid=v.split('_')[-1]
                    m=re.fullmatch(r"https://www\.facebook\.com/"+a+r"/posts/(\d+)/?",url or "")
                    if m and vid.isdecimal():
                        d.execute("insert or replace into fb_receipts values(?,?,?)",(a,vid,a+'_'+m[1]))
    else:
        with source(engine.env['DRAMA_JOB_DB_PATH']) as src:
            for a,n in src.execute("select channel_id,count(*) from drama_youtube_publish where status='published' group by channel_id"):
                rank[a]=n
    cfg=policy()
    d.execute("insert into meta values (?,?)",(int(clock()),cfg['version']))
    d.executemany("insert into jobs values (?,?,'queued',0,0,'','')",((a,rank[a]) for a in items))
    d.commit()

class Once:
    def in_window(self,c):
        return 0<c.when<=self.cutoff

    def reserve(self,c,bad):
        # A durable claim shared with normal moderation. Never replace pending or successful receipts.
        now=int(clock())
        q=self.db.execute("insert or ignore into events values(?,?,?,?,?,?,?,?,?,?,?,?)",
           (self.account,c.id,c.parent,c.post,c.when,", ".join(bad)[:512],c.key(),"pending","awaiting_receipt",now,now+240,self.config["version"]))
        return q.rowcount==1

    def issue(self,ident,why):
        self.work.execute("insert or replace into issues values(?,?,?)",(self.account,str(ident),why))
        if any(s in why for s in ("quotaExceeded","dailyLimitExceeded","rateLimitExceeded","http_429","http_400:4","http_400:17","http_400:32","http_400:613")):
            raise Fault(why)

    def process_comment(self,c):
        checkpoint()
        if not c.id or c.hidden or not self.in_window(c):return
        self.checked+=1
        hosts=engine.domains(c.text)
        for link in c.extra:hosts.update(engine.domains(link))
        if not hosts:return
        self.links+=1
        self.config=policy()
        bad=c.blocked(self.config["domains"])
        if not bad:return
        if self.db.execute("select 1 from events where account=? and cid=?",(self.account,c.id)).fetchone():return
        self.work.execute("insert or ignore into hits values(?,?,?,?)",(self.account,c.id,c.post,', '.join(bad)[:512]))
        try:
            current=self.lookup(c)
            if not current or current.id!=c.id or current.when!=c.when:raise Fault("comment_unavailable")
            if current.hidden or not current.blocked(policy()['domains']):return
            self.verify_post(current)
            self.err=''
            self.apply(current)
            if self.err:self.issue(c.id,self.err)
        except Halt:raise
        except Exception as e:self.issue(c.id,reason(e))

    def advance(self,cursor):
        self.work.execute("update jobs set cursor=?,updated=? where id=?",(cursor or '',int(clock()),self.account))
        self.work.execute("insert or replace into counters values(?,?,?)",(self.account,self.checked,self.links))

    def post(self,pid,records=0,done=0):
        self.work.execute("""insert into posts values(?,?,?,?) on conflict(account,id) do update
           set records=posts.records+excluded.records,done=max(posts.done,excluded.done)""",(self.account,pid,records,done))

    def known(self,pid):
        return self.work.execute("select 1 from posts where account=? and id=? and done=1",(self.account,pid)).fetchone()

class Page(Once,Facebook):
    def posts(self,after=None):
        return self.api(self.account+"/published_posts",fields="id,is_published,comments.filter(stream).order(reverse_chronological).limit(8){"+FIELDS+"}",limit=75,after=after)

    def verify_post(self,c):
        if c.post in self.confirmed:return
        p=self.api(c.post,fields="id,is_published")
        if p.get('id')!=c.post or p.get('is_published') is not True or not c.post.startswith(self.account+"_"):raise Fault("post_not_live")
        self.confirmed.add(c.post)

    def thread(self,pid,j):
        if not pid.startswith(self.account+"_") or self.known(pid):return
        self.post(pid)
        count=0
        seen=set()
        try:
            while True:
                checkpoint()
                if j is None:
                    j=self.api(pid+'/comments',fields=FIELDS,filter='stream',order='reverse_chronological',limit=100)
                for t in j["data"]:
                    try:c=fbcomment(t,pid)
                    except Exception as e:self.issue(t.get('id',pid),reason(e));continue
                    count+=1
                    self.process_comment(c)
                pg=j.get("paging",{})
                if not pg.get("next"):break
                after=pg.get("cursors",{}).get('after')
                if not after or after in seen:raise Fault("invalid_comment_cursor")
                seen.add(after)
                j=self.api(pid+"/comments",fields=FIELDS,filter="stream",order="reverse_chronological",limit=100,after=after)
            self.post(pid,count,1)
        except Halt:raise
        except Exception as e:self.issue(pid,reason(e))

    def videos(self,ids):
        if not ids:return
        checkpoint()
        try:
            params=dict(ids=','.join(ids),fields="id,from,published,post_id,comments.filter(stream).order(reverse_chronological).limit(5){"+FIELDS+"}")
            results=self.request(facebook.URL+engine.env['FB_GRAPH_API_VERSION']+'/',params=params)
        except Fault as e:
            if len(ids)>1 and e.code in ("http_400:100","http_400:33","http_400:12"):
                mid=len(ids)//2
                self.videos(ids[:mid]);self.videos(ids[mid:]);return
            for vid in ids:self.issue(vid,e.code)
            return
        for vid in ids:
            t=results.get(vid) or {}
            if t.get("id")!=vid or t.get("from",{}).get("id")!=self.account or t.get('published') is not True or not str(t.get('post_id','')).isdecimal():
                self.issue(vid,'video_not_confirmed');continue
            self.thread(self.account+'_'+str(t["post_id"]),t.get("comments",{"data":[]}))

    def walk(self,cursor):
        self.pos={'after':cursor} if cursor else {}
        self.login()
        j=self.batch
        while True:
            checkpoint()
            self.config=policy()
            for p in j['data']:
                if p.get("is_published") is True:
                    self.thread(p["id"],p.get("comments",{"data":[]}))
            pg=j.get('paging',{})
            if not pg.get('next'):break
            n=pg.get("cursors",{}).get('after')
            if not n or n==cursor:raise Fault("post_cursor")
            self.advance(n);cursor=n
            j=self.posts(cursor)
        ids=[r[0] for r in self.work.execute("""select v.video from fb_receipts v where v.account=? and not exists
              (select 1 from posts p where p.account=v.account and p.id=v.post and p.done=1)""",(self.account,))]
        for i in range(0,len(ids),35):self.videos(ids[i:i+35])
        self.advance('')

class Channel(Once,YouTube):
    def online(self,ids):
        ids=sorted(set(ids)-self.confirmed)
        for i in range(0,len(ids),50):
            checkpoint()
            j=self.api("videos",part="snippet,status",id=",".join(ids[i:i+50]))
            for t in j.get("items",[]):
                if t["snippet"]["channelId"]==self.account and t["status"]["privacyStatus"]=="public" and t["status"]["uploadStatus"]=="processed":
                    self.confirmed.add(t["id"])
                    self.post(t["id"])

    def verify_post(self,c):
        if c.post not in self.confirmed:raise Fault("video_not_live")

    def entry(self,th):
        sp=th['snippet'];vid=sp.get("videoId")
        if sp.get("channelId")!=self.account or vid not in self.confirmed:return
        root=sp["topLevelComment"]
        if self.work.execute("select 1 from pages where account=? and id=?",(self.account,root['id'])).fetchone():return
        self.process_comment(self.parse(root,vid))
        replies=th.get("replies",{}).get("comments",[])
        count=1
        if sp["totalReplyCount"]>len(replies):
            token=None
            while True:
                checkpoint()
                j=self.api("comments",parentId=root["id"],part="snippet",pageToken=token,maxResults=100,textFormat="plainText")
                for item in j.get("items",[]):
                    if item["snippet"].get("parentId")==root["id"]:
                        self.process_comment(self.parse(item,vid));count+=1
                token=j.get("nextPageToken")
                if not token:break
        else:
            for item in replies:
                if item["snippet"].get("parentId")==root["id"]:
                    self.process_comment(self.parse(item,vid));count+=1
        self.post(vid,count)
        self.work.execute("insert or ignore into pages values(?,?)",(self.account,root["id"]))

    def walk(self,cursor):
        self.login()
        # Refetch a changed page before advancing, since moderation can shift page boundaries.
        while True:
            checkpoint()
            j=self.threads(cursor or None)
            batch=[t for t in j.get('items',[]) if t['snippet'].get('channelId')==self.account and t['snippet'].get('videoId')]
            self.online(t['snippet']['videoId'] for t in batch)
            changed=self.db.total_changes
            for th in batch:
                try:self.entry(th)
                except Halt:raise
                except Exception as e:self.issue(th['id'],reason(e))
            nxt=j.get('nextPageToken')
            if self.db.total_changes!=changed:
                # Restart the current page after a removal, skipping completed threads.
                self.advance(cursor)
                continue
            if not nxt:break
            if nxt==cursor:raise Fault('thread_cursor')
            self.advance(nxt);cursor=nxt
        # Include public uploads that had no comment threads.
        uploads=self.api("channels",part="contentDetails",mine="true")["items"][0]["contentDetails"]["relatedPlaylists"]["uploads"]
        token=None
        while True:
            checkpoint()
            pj=self.api("playlistItems",part="contentDetails",playlistId=uploads,maxResults=50,pageToken=token)
            self.online(t["contentDetails"]["videoId"] for t in pj.get('items',[]))
            token=pj.get("nextPageToken")
            if not token:break
        self.work.execute("update posts set done=1 where account=?",(self.account,))
        self.advance('')

def job(lane,row,info,cutoff):
    a=row['id']
    d=state(lane)
    status='done';err=''
    client=None
    try:
        if info is False:raise Fault("no_active_account")
        client=(Page if lane=="fb" else Channel)(lane,a,policy())
        client.info=info
        client.work=d
        client.cutoff=cutoff
        client.links=0;client.confirmed=set()
        last=d.execute("select seen,links from counters where account=?",(a,)).fetchone()
        if last:client.checked,client.links=last
        client.walk(row['cursor'])
        if d.execute("select 1 from issues where account=? limit 1",(a,)).fetchone():status="partial"
    except Halt:status="queued"
    except Exception as e:
        err=reason(e);status='error'
        if err in ('invalidPageToken','http_400:invalidPageToken','http_400:100','http_400:33'):
            d.execute("update jobs set cursor='' where id=?",(a,))
        if any(t in err for t in ("quotaExceeded","dailyLimitExceeded","rateLimitExceeded","http_429")):status="quota"
    finally:
        if client:
            d.execute("insert or replace into counters values(?,?,?)",(a,client.checked,client.links))
            client.db.close();client.client.close()
        d.execute("update jobs set status=?,error=?,updated=? where id=?",(status,err,int(clock()),a))
        d.close()
    return status,err

def run(lane):
    import fcntl
    assert lane in ("fb","youtube")
    lock=open(BASE/lane/(RUN+".lock"),"a")
    fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    d=init(lane)
    items,_=(facebook if lane=="fb" else youtube).inventory()
    seed(d,lane,items)
    cutoff=d.execute("select start from meta").fetchone()[0]
    d.execute("update jobs set status='queued' where status='running'")
    parallel=6 if lane=="fb" else 2
    active=set()
    print('begin',lane,cutoff,len(items),flush=True)
    with ThreadPoolExecutor(max_workers=parallel) as pool:
        while not stop.is_set():
            if len(active)<parallel:
                rows=d.execute("""select * from jobs where status='queued' or (status='error' and tries<3
                     and error not in ('youtube.force-ssl','no_page_authorization','http_400:10','http_400:190','no_active_account'))
                     or (status='quota' and updated<?) order by case when status='queued' then 0 else tries end,priority desc,id limit ?""",
                    (int(clock())-3600,parallel-len(active))).fetchall()
                for r in rows:
                    d.execute("update jobs set status='running',tries=tries+1,updated=? where id=?",(int(clock()),r['id']))
                    active.add(pool.submit(job,lane,r,items.get(r['id'],False),cutoff))
            if not active:
                if d.execute("select 1 from jobs where status='quota' limit 1").fetchone():
                    stop.wait(120);continue
                break
            completed,active=wait(active,timeout=4,return_when=FIRST_COMPLETED)
            for fut in completed:
                status,err=fut.result()
                if status=="quota":stop.wait(15)
    print('finished',lane,dict(d.execute("select status,count(*) from jobs group by status")),flush=True)
    d.close()

if __name__=='__main__':
    signal.signal(signal.SIGTERM,lambda *_:stop.set())
    run(sys.argv[1])
