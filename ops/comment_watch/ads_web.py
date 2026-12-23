"""Session-authenticated report and restore queue, no Graph credentials."""
import json
import sqlite3
import threading
from contextlib import closing
from http.server import ThreadingHTTPServer
from urllib.parse import urlsplit,parse_qs
import engine, review, web
from ads_source import BRANDS, NOW, day

ROOT='/api/fb-ad-comments/'
SIZE=25
LOCK=threading.Lock()


def snapshot(db):
    result={}
    today=day(3)
    for brand in BRANDS:
        row=db.execute("""select count(*) ads, sum(post!='' and error='') mapped,
            sum(error!='') errors, sum(post='' and error='') waiting
            from ads where day>=? and brand=?""",(today,brand)).fetchone()
        metrics={k:row[k] or 0 for k in row.keys()}
        items=db.execute("""select p.page,p.post,p.error,p.ok,p.last,p.scanned from posts p
            join (select distinct post from ads where post!='' and brand=? and day>=? and error='') x
            on p.post=x.post""",(brand,today))
        pages=set()
        issues={}
        scanned=tried=posts=total=live=social=0
        for page,pid,error,ok,last,count in items:
            posts+=1
            pages.add(page)
            total+=count
            scanned+=bool(ok)
            live+=ok>=NOW()-900
            tried+=bool(last)
            if error=='social':
                social+=1
            elif error and error not in ('continuing','mapping_changed'):
                issues[page,error]=issues.get((page,error),0)+1
        events=dict(db.execute("""select state,count(*) from events e where exists
           (select 1 from history h where h.post=e.post and h.brand=?) group by state""",(brand,)))
        reasons=dict(db.execute("""select error,count(*) from ads where day>=? and brand=?
                    and error!='' group by error""",(today,brand)))
        result[brand]=dict(metrics,posts=posts,pages=len(pages),done=scanned,live=live,
            checked=tried,reads=total,shared=social,events=events,failures=reasons,
            problems=[dict(page=k[0],error=k[1],n=v) for k,v in sorted(issues.items(),key=lambda x:-x[1])])
    return result


def refresh_cache():
    # Recompute aggregates outside HTTP requests. An interrupted update keeps the last good view.
    import time
    while True:
        try:
            with closing(engine.source(engine.BASE/'fb/events.sqlite3')) as db:
                db.execute('begin')
                data=snapshot(db)
            with LOCK:
                CACHE.update(products=data,at=NOW(),fault='')
        except Exception as e:
            with LOCK:CACHE.update(fault=engine.reason(e))
        time.sleep(35)


CACHE={'products':{},'at':0,'fault':''}
FROM=""" from events e left join comment_text t on t.account=e.account and t.cid=e.cid and
       t.fingerprint=e.fingerprint left join fb_cards a on a.account=e.account and a.cid=e.cid
       and a.fingerprint=e.fingerprint """
SELECT="""select e.*,t.body,t.origin,t.review_key,a.title,a.destination,a.origin as card_origin,
       (select max(id) from restore_log r where r.account=e.account and r.cid=e.cid) as attempt """


def activity(db,brand,q,status,page):
    clauses=[]; values=[]
    if brand:
        clauses.append('exists(select 1 from history h where h.post=e.post and h.brand=?)')
        values.append(brand)
    if q:
        clauses.append("""(instr(e.cid,?) or instr(e.domain,?) or instr(e.post,?) or e.account=? or
           exists(select 1 from history h where h.post=e.post and (h.ad=? or h.acct=? or h.buyer=?)))""")
        values.extend([q]*7)
    if status=='review':
        clauses.append("e.state in ('pending','accepted','restoring','failed')")
    elif status=='own':
        clauses.append("e.state in ('own_comment','own_reply')")
    elif status:
        clauses.append('e.state=?')
        values.append(status)
    where=' where '+' and '.join(clauses) if clauses else ''
    total=db.execute('select count(*) from events e'+where,values).fetchone()[0]
    rows=db.execute(SELECT+FROM+where+' order by e.updated desc,e.rowid desc limit ? offset ?',
                    (*values,SIZE,(page-1)*SIZE)).fetchall()
    waiting=set()
    queue=review.inbox('fb')
    if queue.exists() and rows:
        tickets=[review.ticket(r) for r in rows]
        with closing(engine.source(queue)) as inbox:
            waiting={r[0] for r in inbox.execute('select ticket from requests where ticket in ('+
                 ','.join('?' for t in tickets)+')',tickets)}
    results=[]
    for r in rows:
        line={k:r[k] for k in ('account','cid','post','parent','published','domain','state','reason','updated','body')}
        if r['card_origin']:line['card']={'title':r['title'],'url':r['destination']}
        token=review.ticket(r)
        if token and token in waiting:line.update(state='restoring',reason='queued')
        elif token:line['ticket']=token
        line['ads']=[dict(t) for t in db.execute("""select h.brand,h.ad,h.acct,h.buyer,
           case when a.post=h.post then 1 else 0 end as current
           from history h left join ads a on h.ad=a.aid where h.post=?
           order by current desc, h.brand,h.ad""",(r['post'],))]
        results.append(line)
    return dict(rows=results,total=total,page=page,size=SIZE)


def payload(admin,args):
    get=lambda name:args.get(name,[''])[0]
    brand=get('brand')
    if brand and brand not in BRANDS:raise ValueError()
    with LOCK:
        data=dict(CACHE)
    products={}
    for k,v in data['products'].items():
        problems=v['problems']
        products[k]=dict(v,affected=len({x['page'] for x in problems}),problems=problems if admin else [])
    config=engine.policy()
    if not admin:config.pop('by',None)
    with closing(engine.source(engine.BASE/'fb/events.sqlite3')) as db:
        db.execute('begin')
        health={}
        for name,stamp,raw in db.execute('select * from health'):
            meta=json.loads(raw)
            meta.pop('cursor',None)
            if name.startswith('day:') and name[4:]<day(3):continue
            health[name]=dict(meta,stamp=stamp)
        if admin:data['activity']=activity(db,brand,get('q').strip()[:96],get('status'),max(1,min(100000,int(get('page') or 1))))
    data.update(products=products,admin=admin,config=config,now=NOW(),start=day(3),end=day(),health=health)
    return data


def enqueue(obj,actor):
    # Pages beyond the first 50 records must also be recoverable.
    if not isinstance(obj,dict) or not all(isinstance(obj.get(k),str) and obj[k] for k in ('account','cid','ticket')):
        return 400,dict(error='缺少评论标识。')
    key=obj['account'],obj['cid']
    with closing(engine.source(engine.BASE/'fb/events.sqlite3')) as db:
        row=db.execute(SELECT+FROM+' where e.account=? and e.cid=?',key).fetchone()
        if not row or review.ticket(row)!=obj['ticket']:
            return 409,dict(error='评论状态已变动，请刷新后重新核对。')
    with closing(sqlite3.connect(str(review.inbox('fb')),timeout=4)) as db,db:
        db.execute("""create table if not exists requests(id integer primary key,account text,
                 cid text,ticket text unique,actor text,requested integer)""")
        db.execute('insert or ignore into requests(account,cid,ticket,actor,requested) values(?,?,?,?,?)',
                   (*key,obj['ticket'],str(actor['user_id']),NOW()))
    return 202,dict(state='restoring')


class Handler(web.Handler):
    def handle_api(self):
        try:
            u=web.actor(self.headers.get('Cookie',''))
            if not u:return self.send(401,dict(error='请使用飞书登录。'))
            admin=u.get('role')=='admin'
            if not admin and not (u.get('permissions') or {}).get('social_analytics'):
                return self.send(403,dict(error='需要社媒数据报表权限。'))
            url=urlsplit(self.path)
            if self.command=='GET' and url.path==ROOT+'status':
                return self.send(200,payload(admin,parse_qs(url.query)))
            if self.command=='POST' and url.path==ROOT+'restore':
                if not admin or self.headers.get('Origin')!='https://ai.yingliangads.com' or self.headers.get('X-Comment-Watch')!='1':
                    return self.send(403,dict(error='仅管理员可在后台恢复评论。'))
                size=int(self.headers.get('Content-Length',0))
                if not 0<size<4096:raise ValueError()
                with LOCK:reply=enqueue(json.loads(self.rfile.read(size)),u)
                return self.send(*reply)
            return self.send(404,dict(error='地址无效。'))
        except ValueError:return self.send(400,dict(error='请求参数有误。'))
        except Exception:return self.send(503,dict(error='服务暂不可用，请稍后刷新。'))
    do_GET=do_POST=handle_api


if __name__=='__main__':
    if engine.BASE.name!='fb-ads':raise RuntimeError('separate ad ledger required')
    threading.Thread(target=refresh_cache,daemon=True).start()
    ThreadingHTTPServer(('127.0.0.1',18998),Handler).serve_forever()
