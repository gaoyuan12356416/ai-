"""Only operate on current, product-matched Facebook ad stories."""
from contextlib import closing
from collections import deque
import concurrent.futures as futures
import json
import signal
import threading
import time
import sys

import engine
from engine import BASE, Comment, Fault, clock, policy, reason
import facebook
import review
from ads_source import NOW, day, setup, state

# Grant receipts are read-only and stay in the FB Page authority's directory.
facebook.RECEIPTS = BASE.parent/'ops/fb-913-20261221/receipts'
STOP = threading.Event()
SIZE = 35
PERIOD = 900
FIELDS=facebook.FIELDS+',from{id}'


def current(db,post):
    return db.execute("""select 1 from ads where post=? and day>=? and error=''
        and checked>=? limit 1""",(post,day(3),NOW()-86400)).fetchone() is not None


class AdPage(facebook.Facebook):
    page_limit=False

    def observe(self,response,**kwargs):
        super().observe(response,**kwargs)
        self.content_denied=False
        if response.status_code==400:
            try:self.content_denied='pages_read_user_content' in str(response.json()['error']['message'])
            except (AttributeError,KeyError,ValueError,TypeError):pass
        if self.limited:
            try:self.page_limit=str(response.json()['error']['code']) in ('32','80001')
            except (KeyError,ValueError,TypeError):pass

    def in_window(self,c):
        return 0<c.when<=clock()+120

    def lookup(self,c):
        t=self.api(c.id,fields=FIELDS)
        if t.get('id')!=c.id or type(t.get('is_hidden'))!=bool:raise Fault('comment_mismatch')
        fresh=facebook.fbcomment(t,c.post)
        if fresh.when!=c.when or fresh.parent!=c.parent:raise Fault('comment_mismatch')
        if not fresh.author_id and (c.author_id==self.account or getattr(self,'owner_hint','')==c.id):
            fresh.author_id=self.account
        self.can_hide=t.get('can_hide')
        if not fresh.hidden and self.can_hide is False and len(self.creds)<2 and not self.owner_state(fresh):
            raise Fault('cannot_hide')
        return fresh

    def reserve(self,c,bad):
        if c.post not in self.valid_posts or not current(self.db,c.post):
            return False
        return super().reserve(c,bad)

    def many(self,ids,fields):
        # Graph can reject a whole multi-ID read with #10 for one inaccessible
        # story. Do not mark the Page unauthorized if other stories are readable.
        try:return super().many(ids,fields)
        except Fault as exc:
            if (exc.code!='http_400:10' or self.limited or getattr(self,'content_denied',False)
                    or not ids):
                raise
            if len(ids)==1 and self.pos.get('ads_readable'):
                return {}
            if len(ids)==1:raise
            # Confirm that this Page token really reads comments before splitting.
            # Keep the ordinary credential fallback for Page-wide permission errors.
            for pid in dict.fromkeys((ids[0],ids[-1],ids[len(ids)//2])):
                try:obj=self.api(pid,fields=fields)
                except Fault as one:
                    if self.limited or one.code not in ('http_400:10','http_400:100','http_400:33'):raise
                    continue
                if (obj.get('id')==pid and (obj.get('from') or {}).get('id')==self.account
                        and isinstance((obj.get('comments') or {}).get('data'),list)):
                    break
            else:raise
        def read(group):
            if not group:return {}
            try:return facebook.Facebook.many(self,group,fields)
            except Fault as e:
                if self.limited or e.code!='http_400:10' or getattr(self,'content_denied',False):raise
                if len(group)==1:return {}
                mid=len(group)//2
                return {**read(group[:mid]),**read(group[mid:])}
        return {pid:obj,**read([x for x in ids if x!=pid])}

    def posts(self,offset):
        self.start_at=NOW()
        self.since=max(0,min((x['ok'] or 0) for x in self.items)-120)
        since='.since(%d)'%self.since if self.since else ''
        fields='id,from{id},is_published,comments.filter(stream).order(reverse_chronological)'+since
        fields+='.summary(true).limit(12){'+FIELDS+'}'
        return self.many([r['post'] for r in self.items],fields)

    def login(self):
        # Reuse the original Page identity validation and credential fallback.
        super().login()
        self.pos.pop('scope',None)
        self.pos.pop('ai_posts',None)
        self.pos['scope']='ads'

    def walk(self,item,t):
        pid=item['post']
        if t.get('id')!=pid or (t.get('from') or {}).get('id')!=self.account:
            raise Fault('story_unavailable')
        if type(t.get('is_published'))!=bool:raise Fault('unknown_story')
        if not current(self.db,pid):raise Fault('mapping_changed')
        # The social worker owns live posts published by our own video tasks.
        if t['is_published']:
            evidence=self.api(pid,fields='id,object_id')
            if evidence.get('id')!=pid:raise Fault('story_unavailable')
            with closing(engine.source(engine.env['FB_AUTO_POST_DB_PATH'])) as src:
                for name in ('fb_auto_task','fb_video_task'):
                    if src.execute("select 1 from "+name+" where page_id=? and status='published' and graph_post_id in (?,?) limit 1",
                       (self.account,pid,str(evidence.get('object_id') or '-'))).fetchone():
                        return 'social'
        self.valid_posts.add(pid)
        more=item['cursor']
        since=self.since if not more else item['cutoff']
        j=t.get('comments')
        seen=set()
        for n in range(12):
            if more:
                if more in seen:raise Fault('cursor_repeated')
                seen.add(more)
                j=self.api(pid+'/comments',fields=FIELDS,filter='stream',order='reverse_chronological',
                           after=more,limit=100,**({'since':since} if since else {}))
            if not isinstance(j,dict) or not isinstance(j.get('data'),list):
                raise Fault('comments_unavailable')
            for obj in j['data']:
                try:
                    c=facebook.fbcomment(obj,pid)
                    if not isinstance(c.id,str) or type(obj.get('is_hidden'))!=bool:raise Fault('comment_mismatch')
                    self.visit(c)
                except (KeyError,TypeError,ValueError,Fault) as e:
                    self.err=reason(e)
            pg=j.get('paging') or {}
            if not pg.get('next'):return ''
            more=(pg.get('cursors') or {}).get('after')
            if not more:raise Fault('cursor_missing')
            if self.limited or STOP.is_set():break
        if not self.dry:
            self.db.execute("update posts set cursor=?,cutoff=? where post=?",(more,since,pid))
        return 'continuing'

    def scan(self):
        for item in self.items:
            pid=item['post']
            before=self.checked
            try:
                status=self.walk(item,self.batch.get(pid) or {})
            except Exception as e:
                status=reason(e)
                if not self.dry and item['cursor'] and status=='http_400:100':
                    self.db.execute("update posts set cursor='' where post=?",(pid,))
            if not self.dry:
                when=NOW()
                ok=not status
                if ok:self.pos['ads_readable']=True
                # A paginated sweep only advances its watermark once all pages are consumed.
                self.db.execute("""update posts set last=case when ? then last else ? end,ok=case when ? then ? else ok end,
                    due=?,error=?,scanned=scanned+?,cursor=case when ? then '' else cursor end
                    where post=?""",(bool(item['cursor']),self.start_at,ok,(item['last'] or item['due']) if item['cursor'] else self.start_at,when+(8 if status=='continuing'
                         else 86400 if status=='social' else PERIOD), status,self.checked-before,ok,pid))
            if self.limited:raise Fault('limited')

    def visit(self,c):
        if c.hidden or not c.blocked(self.config['domains']):
            self.checked+=1
            return
        # Never re-hide a social restore or a comment with an unresolved social receipt.
        if getattr(self,'social',None) and self.social.execute("""select 1 from events
           where account=? and cid=? and state in ('restored','restoring','pending','accepted','verified','own_reply','own_comment')""",
           (self.account,c.id)).fetchone():
            self.checked+=1
            return
        self.owner_hint=c.id if c.author_id==self.account else ''
        try:super().visit(c)
        finally:self.owner_hint=''

    def reconcile(self):
        # Include old ambiguous requests even after delivery ended. Only a read can resolve them.
        for row in self.db.execute("""select * from events where account=? and state in ('pending','accepted')
            and check_at<=? order by check_at limit 20""",(self.account,NOW())).fetchall():
            c=Comment(row['cid'],row['published'],'',row['post'],row['parent'])
            self.db.execute("update events set check_at=? where account=? and cid=?",(NOW()+900,self.account,c.id))
            try:
                if self.confirm(c):
                    self.db.execute("""update events set state='verified',updated=?,reason=''
                        where account=? and cid=? and state in ('accepted','pending')""",(NOW(),self.account,c.id))
            except Exception as e:self.err=reason(e)
        super().reconcile()


def run_page(page,items,loader,dry=False):
    try:
        w=AdPage('fb',page,policy(),dry)
        w.items=items
        w.info=loader
        with closing(engine.source(BASE.parent/'fb/events.sqlite3')) as social:
            w.social=social
            row=social.execute('select position from accounts where id=?',(page,)).fetchone()
            if row and not w.pos.get('operator'):
                w.pos['operator']=json.loads(row[0]).get('operator')
            result=w.process()
        return result.get('error',''),w.limited and not w.page_limit,len(w.valid_posts) if hasattr(w,'valid_posts') else 0,w.checked
    except Exception as e:return reason(e),False,0,0


def smaller_queue(db):
    # The first delivery partitions contain many more DramaWave pages. Give
    # FreeReels a share of starts while preserving the common oldest-first queue.
    return deque(x[0] for x in db.execute("""select a.page from ads a indexed by ads_start
        join posts p on a.post=p.post where a.brand='979' and a.day>=? and a.error=''
        and p.due<=? group by a.page order by min(p.due),max(p.priority) desc""",(day(3),NOW())))


def due(db,busy,count,dry=False,preferred=None):
    if count<1:return {}
    # Newly readable Pages use due=1. Deduplicate that short lane before the
    # normal post window so one large backfill cannot occupy the entire window.
    window=count+len(busy)+12
    since=day(3)
    pages=db.execute("""select distinct page from posts indexed by due_posts
        where due<=1 and through>=? order by due,page limit ?""",(since,window)).fetchall()
    pages+=db.execute("""select page from (select page,due,priority from posts indexed by due_posts
        where due>1 and due<=? and through>=? order by due limit 3500)
        group by page order by min(due),max(priority) desc limit ?""",(NOW(),since,window)).fetchall()
    picks=[]
    if preferred:
        while preferred and len(picks)<max(1,count//5):
            p=preferred.popleft()
            if p not in busy:picks.append((p,))
    groups={}
    for page, in picks+list(pages):
        if page in groups:continue
        if page in busy:continue
        last=db.execute('select last,status from accounts where id=?',(page,)).fetchone()
        if not dry and last and last['status'] in ('missing_pages_read_user_content','no_page_authorization','http_400:10','http_400:190') and last['last']+PERIOD>NOW() and facebook.granted_at(page)<=last['last']:
            db.execute('update posts set due=?,last=?,error=? where page=? and due<=?',
                       (last['last']+PERIOD,last['last'],last['status'],page,NOW()))
            continue
        rows=db.execute("""select * from posts where page=? and due<=? and through>=?
          order by due,priority desc limit ?""",(page,NOW(),day(3),SIZE)).fetchall()
        valid=[r for r in rows if current(db,r['post'])]
        if not dry and len(valid)!=len(rows):
            db.executemany("update posts set due=?,error='mapping_changed' where post=?",
                           [(NOW()+1800,x['post']) for x in rows if x not in valid])
        if valid:groups[page]=valid
        if len(groups)>=count:break
    return groups


class KnownPages:
    def __init__(self,db):self.db=db
    def __contains__(self,page):
        return self.db.execute('select 1 from events where account=? limit 1',(page,)).fetchone() is not None
    def __getitem__(self,page):return None


def restores():
    with closing(engine.ledger('fb')) as db:
        while not STOP.wait(2):
            if review.inbox('fb').is_file():review.process_one('fb',AdPage,KnownPages(db))
            row=db.execute("""select * from events where state in ('pending','accepted') and check_at<=?
                order by check_at limit 1""",(NOW(),)).fetchone()
            if not row:continue
            key=(row['account'],row['cid'])
            if not db.execute("""update events set check_at=? where account=? and cid=? and check_at=?
                and state in ('pending','accepted')""",(NOW()+900,*key,row['check_at'])).rowcount:continue
            try:
                with review.client(AdPage,'fb',row['account'],KnownPages(db)) as w:
                    if review.inspect(w,row).hidden:
                        db.execute("""update events set state='verified',updated=?,reason=''
                           where account=? and cid=? and state in ('accepted','pending')""",(NOW(),*key))
            except Exception as exc:
                print('readback',reason(exc),flush=True)


def run(db,dry):
    running={}
    if not dry:
        restore=threading.Thread(target=restores)
        restore.start()
    publish=0
    limited=0
    hold=0
    preferred=deque()
    rebalance=0
    cap=18
    increase=NOW()+25
    with futures.ThreadPoolExecutor(36) as pool, futures.ThreadPoolExecutor(3) as sources:
        while not STOP.is_set():
            for p in list(running):
                if not running[p].done():continue
                err,rate,read,n=running.pop(p).result()
                if dry:print('check',p,err,read,n,flush=True)
                elif err:
                    delay=120 if rate or err=='readonly_source' else PERIOD
                    if not read:
                        db.execute("""update posts set due=?,last=?,error=? where page=? and due<=?""",
                            (NOW()+delay,NOW(),err,p,NOW()))
                if rate:
                    limited+=1
                    cap=max(4,cap//2)
                    increase=NOW()+120
                    hold=NOW()+30
            if not dry and NOW()>=publish:
                state(db,'worker',dict(running=len(running),limits=limited,hold=hold,cap=cap))
                publish=NOW()+10
            if dry and publish and not running:return
            if NOW()>=increase:
                cap=min(36,cap+6)
                increase=NOW()+25
            if NOW()>=rebalance:
                preferred=smaller_queue(db)
                rebalance=NOW()+45
            slots=0 if NOW()<hold or (dry and publish) else (6 if dry else cap-len(running))
            if slots>=3:
                groups=due(db,running,slots,dry,preferred)
                if dry:publish=1
                if groups:
                    loader=sources.submit(facebook.credentials_many,list(groups))
                    for page,items in groups.items():
                        if STOP.is_set():break
                        running[page]=pool.submit(run_page,page,items,loader,dry)
                        STOP.wait(.06)
            STOP.wait(.20 if running else 1)
    if not dry:restore.join()


if __name__=='__main__':
    import fcntl
    if BASE.name!='fb-ads':raise RuntimeError('separate ad ledger required')
    signal.signal(signal.SIGTERM,lambda *_:STOP.set())
    with open(BASE/'worker.lock','a') as lock,closing(setup()) as db:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        try:run(db,'--dry' in sys.argv)
        finally:STOP.set()
