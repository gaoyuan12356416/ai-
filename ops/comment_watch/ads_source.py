"""Positive Facebook delivery -> exact product -> current Meta story. No ad writes."""
import concurrent.futures as futures
from collections import defaultdict
from contextlib import closing
import datetime as dt
import json
import os
import re
import time

import requests
import engine
from engine import Fault, reason

BRANDS = {'1479':'DramaWave', '979':'FreeReels'}
BJ = dt.timezone(dt.timedelta(hours=8))
ID = re.compile(r'[1-9][0-9]{3,26}')
NOW = lambda: int(time.time())


def day(offset=0):
    return (dt.datetime.now(BJ).date()-dt.timedelta(days=offset)).isoformat()


def state(db, name, value):
    db.execute('insert or replace into health values(?,?,?)',
               (name, NOW(), json.dumps(value, separators=(',',':'))))


def setup():
    db = engine.setup('fb')
    db.executescript("""
    CREATE TABLE IF NOT EXISTS health(name TEXT PRIMARY KEY, stamp INTEGER, data TEXT);
    CREATE TABLE IF NOT EXISTS ads(
      aid TEXT PRIMARY KEY, brand TEXT, acct TEXT, buyer TEXT, operator TEXT,
      day TEXT, cost REAL, page TEXT DEFAULT '', post TEXT DEFAULT '',
      checked INTEGER DEFAULT 0, due INTEGER DEFAULT 0, error TEXT DEFAULT '');
    CREATE INDEX IF NOT EXISTS ads_due ON ads(due,operator);
    CREATE INDEX IF NOT EXISTS ads_start ON ads(brand,due,cost DESC);
    CREATE INDEX IF NOT EXISTS ads_story ON ads(post,brand,day);
    CREATE TABLE IF NOT EXISTS posts(
      post TEXT PRIMARY KEY, page TEXT, through TEXT, priority REAL,
      due INTEGER DEFAULT 0, last INTEGER DEFAULT 0, ok INTEGER DEFAULT 0,
      scanned INTEGER DEFAULT 0, error TEXT DEFAULT '', cursor TEXT DEFAULT '',
      cutoff INTEGER DEFAULT 0);
    CREATE INDEX IF NOT EXISTS due_posts ON posts(due,page);
    CREATE INDEX IF NOT EXISTS by_page ON posts(page,due);
    CREATE TABLE IF NOT EXISTS history(
      post TEXT,brand TEXT,ad TEXT,acct TEXT,buyer TEXT,PRIMARY KEY(post,brand,ad));
    CREATE INDEX IF NOT EXISTS event_post ON events(post);
    """)
    return db


def connection():
    import pymysql
    env = os.environ
    if (env['FB_AUTO_MYSQL_HOST'],env['FB_AUTO_MYSQL_PORT']) != ('101.32.56.53','63350'):
        raise Fault('readonly_source')
    c = pymysql.connect(host=env['FB_AUTO_MYSQL_HOST'],port=63350,user=env['FB_AUTO_MYSQL_USER'],
        password=env['FB_AUTO_MYSQL_PASSWORD'],database='kunlunads_dev',charset='utf8mb4',
        connect_timeout=5,read_timeout=14,write_timeout=6,autocommit=True)
    with c.cursor() as q:
        q.execute('SET SESSION MAX_EXECUTION_TIME=8500')
        q.execute('SET SESSION TRANSACTION READ ONLY')
        q.execute('SELECT @@read_only')
        if q.fetchone() != (1,):
            c.close()
            raise Fault('readonly_source')
    return c


def family(rows):
    # Do not infer a product from an ad name or a shared app ID.
    tree = {str(i):(str(parent),str(user)) for i,parent,user in rows}
    result = {}
    for product,(_,default) in tree.items():
        root, seen = product,set()
        while root in tree and root not in BRANDS and root not in seen:
            seen.add(root)
            root=tree[root][0]
        if root in BRANDS and root in tree:
            result[product] = (root, default if default.isdigit() and int(default)>0 else tree[root][1])
    return result


def identify(delivered, records, products, date):
    found = defaultdict(set)
    for aid,acct,prod,buyer,route in records:
        aid,acct,prod = str(aid),str(acct),str(prod)
        if aid not in delivered or delivered[aid][0]!=acct:
            continue
        if prod not in products:
            found[aid].add(None)
            continue
        root,default = products[prod]
        who = str(buyer) if str(route)=='-1' else default
        found[aid].add((root,acct,str(buyer),who))
    for aid, variants in found.items():
        if len(variants)!=1 or None in variants:
            continue
        yield (aid,*next(iter(variants)),date,delivered[aid][1])


def persist(db, rows):
    db.execute('begin immediate')
    with db:
        db.executemany("""insert into ads(aid,brand,acct,buyer,operator,day,cost)
            values(?,?,?,?,?,?,?) on conflict(aid) do update set
            day=excluded.day,cost=excluded.cost,operator=excluded.operator,buyer=excluded.buyer,
            due=case when ads.operator!=excluded.operator then 0 else ads.due end
            where excluded.day>=ads.day and ads.brand=excluded.brand and ads.acct=excluded.acct""",rows)
        db.executemany("""update posts set through=max(through,?),priority=max(priority,?)
          where post=(select post from ads where aid=? and brand=? and acct=?)""",
          [(r[5],r[6],r[0],r[1],r[2]) for r in rows])


def block(q,date,cursor,limit=4800):
    # The covering index ends with the primary ad ID. Never offset across daily partitions.
    args = [date]
    after = ''
    if cursor:
        a,c,i = cursor
        after = ' AND (ad_account_id>%s OR (ad_account_id=%s AND (spend>%s OR (spend=%s AND id>%s))))'
        args.extend([a,a,c,c,int(i)])
    q.execute("""SELECT ad_account_id,spend,id FROM ads_facebook_insights FORCE INDEX(cdas)
       WHERE category=2 AND dt=%s AND spend>0"""+after+
       " ORDER BY ad_account_id,spend,id LIMIT %s",(*args,limit))
    return q.fetchall()


def contexts(q, ids):
    q.execute("""SELECT a.ad_id,a.ad_account_id,a.product,a.user_id,b.default_token
       FROM ads_facebook_auto_created_data a FORCE INDEX(ad_id)
       LEFT JOIN ads_template_make_queue b ON b.id=a.publish_queue_id WHERE a.ad_id IN %s""",(tuple(ids),))
    return q.fetchall()


def discover(stop):
    # Keep a resumable cursor per statistics date. Prioritize new delivery but keep advancing backfill.
    with closing(engine.ledger('fb')) as db:
        while not stop.is_set():
            try:
                with closing(connection()) as c,c.cursor() as q:
                    q.execute('SELECT id,ads_app_id,default_user FROM ads_apps_setting WHERE platform_id=0')
                    products=family(q.fetchall())
                    if set(BRANDS)-products.keys(): raise Fault('missing_products')
                    for _ in range(12):
                        if stop.is_set():return
                        tasks=[]
                        for age in range(4):
                            date=day(age)
                            val=db.execute('select data from health where name=?',('day:'+date,)).fetchone()
                            progress=json.loads(val[0]) if val else {}
                            if progress.get('next',0)<=NOW():
                                tasks.append((progress.get('turn',0),age,date,progress))
                        if not tasks:break
                        _,age,date,p=min(tasks)
                        if not p.get('cursor'):
                            p=dict(start=NOW(),n=0,hits=0,finished=p.get('finished',0))
                        rows=block(q,date,p.get('cursor'))
                        if rows:
                            for n in range(0,len(rows),1600):
                                if stop.is_set():return
                                part={str(i):(a,float(v)) for a,v,i in rows[n:n+1600]
                                      if ID.fullmatch(str(i)) and re.fullmatch(r'act_[1-9]\d+',a or '')}
                                if not part:continue
                                matches=list(identify(part,contexts(q,part),products,date))
                                persist(db,matches)
                                p['hits']+=len(matches)
                            p['n']+=len(rows)
                            p['cursor']=list(map(str,rows[-1]))
                            p['turn']=NOW()+(0 if not age else 3)
                        else:
                            p.update(finished=NOW(),next=NOW()+[600,2400,21600,43200][age],cursor=None)
                        state(db,'day:'+date,p)
                        state(db,'source',dict(date=date,error=''))
                        if stop.wait(.25):return
                if not tasks:stop.wait(40)
            except Exception as ex:
                state(db,'source',dict(error=reason(ex)))
                stop.wait(45)


def resolve(row,obj):
    if obj.get('id')!=row['aid'] or 'act_'+str(obj.get('account_id'))!=row['acct']:
        return '','','ad_identity'
    cr=obj.get('creative') or {}
    pid=cr.get('effective_object_story_id') or ''
    p,_,s=pid.partition('_')
    if not (ID.fullmatch(p) and ID.fullmatch(s) and str(cr.get('actor_id') or p)==p):
        return '','','missing_story'
    return p,pid,''


def read_ads(rows,key):
    if not key:return {},'no_ad_authorization'
    ids=','.join(x['aid'] for x in rows)
    try:
        with requests.Session() as client:
            client.trust_env=False
            r=client.get('https://graph.facebook.com/'+os.environ['FB_GRAPH_API_VERSION']+'/',
                params=dict(ids=ids,fields='id,account_id,creative{id,actor_id,effective_object_story_id}'),
                headers={'Authorization':'Bearer '+key},timeout=(5,20),allow_redirects=False)
            data=r.json()
            if r.status_code!=200 or 'error' in data:
                code=str((data.get('error') or {}).get('code') or r.status_code)
                return {},'ad_api_'+(code if code.isdigit() else 'error')
            return data,''
    except Exception as e:return {},reason(e)


def map_rows(db,rows,data,error):
    now=NOW()
    db.execute('begin immediate')
    with db:
        for m in rows:
            g,p,e=resolve(m,data.get(m['aid']) or {}) if not error else ('','',error)
            if e:
                db.execute('update ads set due=?,error=? where aid=?',(now+(1800 if e in ('ad_api_100','ad_identity','missing_story') else 900),e,m['aid']))
                continue
            db.execute("""update ads set page=?,post=?,checked=?,due=?,error='' where aid=?""",
                       (g,p,now,now+21600,m['aid']))
            db.execute("""insert into posts(post,page,through,priority,due) values(?,?,?,?,?)
               on conflict(post) do update set through=max(through,excluded.through),
               priority=max(priority,excluded.priority)""",(p,g,m['day'],m['cost'],now))
            db.execute('insert or replace into history values(?,?,?,?,?)',(p,m['brand'],m['aid'],m['acct'],m['buyer']))


def keys(operators):
    with closing(connection()) as c,c.cursor() as q:
        q.execute("""select user_id,accessToken from ads_facebook_info where user_id in %s
          and trim(accessToken)<>''""",(tuple(int(x) for x in operators if x.isdigit()) or (0,),))
        pool=defaultdict(set)
        for op,token in q.fetchall():pool[str(op)].add(token)
        return {k:next(iter(v)) for k,v in pool.items() if len(v)==1}


def mapper(stop):
    with closing(engine.ledger('fb')) as db,futures.ThreadPoolExecutor(max_workers=4) as pool:
        while not stop.is_set():
            try:
                rows=[]
                for brand in BRANDS:
                    for op,n in (('due=0',1500),('due>0 and due<=?',500)):
                        args=(brand,day(3)) if op=='due=0' else (brand,day(3),NOW())
                        rows.extend(db.execute("select * from ads indexed by ads_start where brand=? and day>=? and "+
                            op+" order by due,cost desc limit "+str(n),args).fetchall())
                if not rows:
                    stop.wait(5)
                    continue
                groups=defaultdict(list)
                for x in rows:groups[x['operator']].append(x)
                creds=keys(groups)
                jobs=[(part[i:i+40],creds.get(k)) for k,part in groups.items() for i in range(0,len(part),40)]
                while jobs and not stop.is_set():
                    work=[]
                    for items,key in jobs[:4]:
                        work.append((items,key,pool.submit(read_ads,items,key)))
                        if stop.wait(.22):break
                    del jobs[:4]
                    for batch,key,f in work:
                        obj,err=f.result()
                        if err=='ad_api_100' and len(batch)>1:
                            mid=len(batch)//2
                            jobs.extend([(batch[:mid],key),(batch[mid:],key)])
                        else:map_rows(db,batch,obj,err)
                        state(db,'mapping',dict(error=err))
                        if err in ('ad_api_4','ad_api_17','ad_api_32','ad_api_613','ad_api_429','ad_api_80001','ad_api_368'):
                            stop.wait(120)
            except Exception as ex:
                state(db,'mapping',dict(error=reason(ex)))
                stop.wait(30)

if __name__=='__main__':
    import fcntl,signal,threading
    if engine.BASE.name!='fb-ads':raise RuntimeError('separate ad ledger required')
    stop=threading.Event()
    signal.signal(signal.SIGTERM,lambda *_:stop.set())
    with open(engine.BASE/'catalog.lock','a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        setup().close()
        with futures.ThreadPoolExecutor(2) as pool:
            tasks=[pool.submit(run,stop) for run in (discover,mapper)]
            futures.wait(tasks,return_when=futures.FIRST_COMPLETED)
            stop.set()
            for task in tasks:task.result()
