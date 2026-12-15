"""Filter by field, aggregate in cents and paginate the result on the server."""
from contextlib import closing
import json
import re
import sqlite3

from catalog import ROOT

SIZE = 40
MEASURES = 'sp iaa iap users orders ads credit'.split()
ORDER = {'spend':'sp','revenue':'iaa+iap','roas':'(iaa+iap)*1.0/nullif(sp,0)',
         'iaa':'iaa','iap':'iap','ads':'ads','orders':'orders','users':'users','date':'period'}
NUMERIC = re.compile(r'[0-9]{1,20}')


def report(params, root=ROOT):
    with closing(sqlite3.connect('file:'+str(root/'report.sqlite')+'?mode=ro&immutable=1',uri=True)) as cn:
        cn.execute('PRAGMA temp_store=MEMORY')
        cn.execute('PRAGMA cache_size=-60000')
        cn.execute('PRAGMA mmap_size=536870912')
        return fetch(cn, params, root)


def fetch(cn, params, root=ROOT):
    info = json.loads(cn.execute("SELECT body FROM info").fetchone()[0])
    days = info['days']
    arg = lambda name: str(params.get(name,'')).strip()
    last = arg('end') or (days[-2] if len(days)>1 else days[0])
    first = arg('start') or last
    preset = arg('preset')
    if preset=='yesterday':
        first = last = days[max(0,len(days)-2)]
    elif preset in ('today','month','week'):
        last = days[-1]
        first = days[0] if preset=='month' else days[max(0,len(days)-7)] if preset=='week' else last
    if first not in days or last not in days or first>last:
        raise ValueError('请选择已更新的日期范围')
    if any(len(str(v))>500 for v in params.values()):
        raise ValueError('输入过长')
    cond = ['d.day BETWEEN ? AND ?']
    vals = [first,last]
    ref_override = {}
    for name, field in [('series','m.series'),('cid','m.cid'),('lang','m.lang'),('mid','d.mid')]:
        v = arg(name)
        if v:
            cond.append(field+'=?')
            vals.append(v)
    for name,field in [('name','m.name'),('title','m.title')]:
        for token in arg(name).split()[:12]:
            cond.append('instr(lower('+field+'),lower(?))>0')
            vals.append(token)
    if arg('mode'):
        cond.append('m.mode=?')
        vals.append(arg('mode'))
    if arg('scope')=='added':
        cond.append('m.added=1')
    elif arg('scope')=='changed':
        cond.append('m.changed=1')
    for kind in ('ad','video','creative','post'):
        q = arg(kind)
        if not q:
            continue
        full_story = kind=='post' and re.fullmatch(r'[0-9]{1,20}_[0-9]{1,20}', q)
        if full_story:
            q = q.split('_')[1]
        if not NUMERIC.fullmatch(q):
            raise ValueError('编号只支持完整数字')
        hits = dict(cn.execute('SELECT mid,ref FROM lookup WHERE kind=? AND value=?',(kind,q)))
        if full_story:
            hits = {mid:ref for mid,ref in hits.items() if json.loads(ref or cn.execute(
                'SELECT ref FROM material WHERE mid=?',(mid,)).fetchone()[0])[4]==arg('post')}
        if kind=='ad' and int(q)<2**63:
            with closing(sqlite3.connect('file:'+str(root/'catalog.db')+'?mode=ro',uri=True,timeout=3)) as index:
                candidates = [mid for mid, in index.execute('SELECT mid FROM ads WHERE ad=? AND mid>0',(int(q),))]
            actual = set()
            for mid in candidates:
                if cn.execute("SELECT 1 FROM members WHERE mid=? AND day BETWEEN ? AND ? AND instr(ids,?)>0 LIMIT 1",
                              (mid,first,last,' '+q+' ')).fetchone():
                    actual.add(mid)
            if actual:
                hits = {mid:hits.get(mid,'') for mid in actual}
        if hits:
            cond.append('d.mid IN ('+','.join('?' for _ in hits)+')')
            vals.extend(hits)
            for mid,ref in hits.items():
                if ref:
                    ref_override[mid] = json.loads(ref)
        else:
            cond.append('0')
    mode_day = arg('view')=='day'
    where = ' AND '.join(cond)
    table = 'daily d'
    if 'm.' in where:
        table += ' JOIN material m ON d.mid=m.mid'
    filtered = ' FROM '+table+' WHERE '+where
    sums = ','.join('sum(d.'+key+') AS '+key for key in MEASURES)
    if mode_day:
        grouped = 'SELECT d.mid,d.day AS period,d.sp,d.iaa,d.iap,d.users,d.orders,d.ads,d.credit,d.own'+filtered
    else:
        grouped = "SELECT d.mid,'' AS period,"+sums+",max(d.own) AS own"+filtered+" GROUP BY d.mid"
    cn.execute('CREATE TEMP TABLE chosen AS '+grouped,vals)
    n,names,*sums_all = cn.execute('SELECT count(*),count(distinct mid),'+','.join('sum('+k+')' for k in MEASURES)+' FROM chosen').fetchone()
    pages = max(1,(n+SIZE-1)//SIZE)
    page = min(pages,max(1,int(arg('page') or 1)))
    sort = ORDER.get(arg('sort'),'sp')
    direction = ' ASC' if arg('dir')=='asc' else ' DESC'
    order = sort+direction+',sp DESC,mid,period DESC'
    if mode_day and not arg('sort'):
        order = 'period DESC,sp DESC,mid'
    result = []
    items = list(cn.execute('SELECT * FROM chosen ORDER BY '+order+' LIMIT ? OFFSET ?',(SIZE,(page-1)*SIZE)))
    for mid,period,sp,iaa,iap,users,orders,adcount,matched,own in items:
        cid,name,series,title,lang,mode,added,changed,encoded = cn.execute(
            'SELECT cid,name,series,title,lang,mode,added,changed,ref FROM material WHERE mid=?',(mid,)).fetchone()
        ref = ref_override.get(mid) or json.loads(encoded)
        if mid in ref_override:
            own = cn.execute("SELECT 1 FROM members WHERE mid=? AND day BETWEEN ? AND ? AND instr(ids,?)>0 LIMIT 1",
                             (mid,period or first,period or last,' '+ref[0]+' ')).fetchone() is not None
        exact_ad = arg('ad')
        result.append(dict(mid=mid,day=period,cid=cid,name=name,series=series,title=title,lang=lang,
                     added=added,changed=changed,ref=ref,same=bool(own and not ref[8] and (not exact_ad or ref[0]==exact_ad)),
                     figures=[sp,iaa,iap,users,orders,adcount,matched]))
    if len(cond)==1:
        trend = [[d,*info['totals'][d]] for d in days if first<=d<=last]
    else:
        trend = list(cn.execute('SELECT d.day,count(*),'+sums+filtered+' GROUP BY d.day ORDER BY d.day',vals))
    return dict(start=first,end=last,items=result,trend=trend,totals=[x or 0 for x in sums_all],
                page=page,size=SIZE,pages=pages,n=n,names=names,days=days,languages=info['languages'],
                generated=info['generated'],asof=info['asof'][last],live=last==days[-1])
