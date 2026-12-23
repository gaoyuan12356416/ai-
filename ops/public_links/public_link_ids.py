"""Read-only public-ID adapter. Restore the original frozen key before attribution.

A missing name/empty provenance never overwrites a *different* supplied
provenance. Only the exact registered public value at its effective site can
resolve. Keep date, eligibility, global ownership and amount checks downstream.
"""
from contextlib import closing
from datetime import datetime,timezone
import os
from pathlib import Path
import sqlite3

DB=Path(os.environ.get('AI_PUBLIC_ID_DATABASE','/mnt/data-disk/ai-public-links/state/ids.sqlite3'))
BLANK={'','0','None','null','undefined'}
GENERIC={'2250':{'0001':'TTpost'},'2284':{'yt_landing_search':'YouTubeSearch','yt_landing_featured':'YouTubeFeatured'}}
MARKER='!public-v2'


def reader():
    return sqlite3.connect(DB.resolve().as_uri()+'?mode=ro',uri=True,timeout=6)


def day_of(ts):
    return datetime.fromtimestamp(int(ts),timezone.utc).date().isoformat()


def start_day():
    with closing(reader()) as db:
        row=db.execute("SELECT value FROM meta WHERE key='activate'").fetchone()
        return day_of(row[0]) if row else '9999-12-31'


def blank_sql():
    return ("(adset_id IS NULL OR BINARY adset_id IN ('','0','null','undefined')) AND "
            "(ad_id IS NULL OR BINARY ad_id IN ('','0','null','undefined'))")


def missing_fb(sql,end):
    if end < start_day():
        return []
    return [sql.replace('FORCE INDEX(adset_dt)','FORCE INDEX(sd)').replace(
        'GROUP BY dt,BINARY campaign_id','AND '+blank_sql()+' GROUP BY dt,BINARY campaign_id')]


def fetch(site,keys):
    """An in-memory page of lookups, not one connection per bill."""
    keys=list(set(str(k) for k in keys if k))
    out={}
    if not keys:
        return out
    with closing(reader()) as db:
        stamp=db.execute("SELECT value FROM meta WHERE key='activate'").fetchone()
        if not stamp:
            return out
        first=day_of(stamp[0])
        for i in range(0,len(keys),450):
            batch=keys[i:i+450]
            sql='SELECT public,original,name,page,material,channel,created,dp FROM links WHERE site=? AND public IN ('+','.join('?'*len(batch))+')'
            for public,old,c,page,material,channel,created,dp in db.execute(sql,[site]+batch):
                out[public]=(old,c,page,material,channel,max(first,day_of(created)),dp)
    return out


def restore(row,item):
    if not item:
        return row
    old,name,page,material,channel,since,dp=item
    if str(row.get('date') or '9999-12-31')<since:
        return row
    site=str(row['site_id'])
    if site=='2310':
        if any(str(row.get(k) or '') not in BLANK for k in ('adset_id','ad_id')):
            return row
        if str(row.get('campaign') or '') not in BLANK:
            return row
        return dict(row,campaign_id=old,adset_id=page,ad_id=material)
    if site=='2250':
        # Keep separate public keys through warehouse aggregation. The legacy
        # outcome collector still reconciles the original 0001 / TTpost pair.
        if old=='0001' and name=='TTpost' and channel in ('Search','Featured'):
            if str(row.get('campaign') or '') in BLANK | {name} and not page and not material:
                return dict(row,campaign=name,tiktok_landing_drama=dp,tiktok_landing_source=channel)
            return row
        if str(row.get('campaign') or '') not in BLANK:
            return row
        return dict(row,campaign_id=old,campaign=name)
    if site in ('2116','2284') and old!=row.get('campaign_id'):
        return dict(row,campaign_id=old)
    return row


def normalize(rows):
    rows=list(rows)
    by_site={}
    for row in rows:
        site=str(row.get('site_id') or '')
        if site not in ('2116','2250','2284','2310'):
            continue
        if site=='2310' and str(row.get('adset_id') or '') not in BLANK:
            continue
        if site=='2250' and str(row.get('campaign') or '') not in BLANK | {'TTpost'}:
            continue
        by_site.setdefault(site,set()).add(str(row.get('campaign_id') or ''))
    index={s:fetch(s,keys) for s,keys in by_site.items()}
    return [restore(r,index.get(str(r.get('site_id')),{}).get(str(r.get('campaign_id') or ''))) for r in rows]


def by_original(site, originals):
    """Use only sites whose original IDs are unique within that site."""
    if site not in ('2116','2284','2310'):
        raise ValueError('unsupported source')
    original=set(map(str,originals))
    result={}
    if not original:
        return result
    with closing(reader()) as db:
        if not db.execute("SELECT 1 FROM meta WHERE key='activate'").fetchone():
            return result
        ids=list(original)
        for start in range(0,len(ids),450):
            batch=ids[start:start+450]
            for old,public,page,material in db.execute('SELECT original,public,page,material FROM links WHERE site=? AND original IN ('+
                    ','.join('?'*len(batch))+')',[site]+batch):
                result[old]=(public,page,material)
    return result


def feedback(query,tasks,start,end):
    if end<start_day():
        return []
    by_id={str(t['id']):t for t in tasks}
    mapped=by_original('2310',by_id)
    public={cid:old for old,(cid,page,ad) in mapped.items()
            if page==str(by_id[old]['page_id']) and ad==str(by_id[old]['material_id'])}
    if not public:
        return []
    ids=','.join('CONVERT(0x'+k.encode().hex()+' USING utf8mb4)' for k in public)
    rows=query("SELECT /*+ MAX_EXECUTION_TIME(15000) */ JSON_OBJECT('dt',dt,'campaign_id',MIN(campaign_id),'amount',SUM(dnu_revenue)) "
               "FROM ads_facebook_page_insight FORCE INDEX(c_id_dt) WHERE campaign_id IN ("+ids+") AND "
               "dt BETWEEN '"+max(start_day(),start)+"' AND '"+end+"' AND site_id='2310' AND "+blank_sql()+
               " AND COALESCE(campaign,'') IN ('','0','null','undefined') GROUP BY dt,BINARY campaign_id LIMIT 20001")
    if len(rows)>20000:
        raise ValueError('public feedback overflow')
    return [dict(r,campaign_id=public[r['campaign_id']],material_id=by_id[public[r['campaign_id']]]['material_id'])
            for r in rows if r['campaign_id'] in public]


def outcome_records(rows,site,day):
    index=fetch(site,[r['cid'] for r in rows if str(r.get('name') or '') in BLANK])
    for r in rows:
        if str(r.get('name') or '') not in BLANK:
            continue
        key=str(r.get('cid') or '')
        hit=index.get(key)
        if hit and day>=hit[5]:
            r['cid'],r['name']=hit[:2]
        elif key in GENERIC.get(site,{}) and day>=start_day():
            r['name']=GENERIC[site][key]
        else:
            continue
        if (str(r.get('channel') or '') in BLANK and
                (r.get('label') or '').startswith('-'+('tl2-' if site=='2250' else 'yl2-'))):
            r['channel']=MARKER
    return rows


def pinned_id(site,fields,content):
    with closing(reader()) as db:
        rows=db.execute('SELECT public FROM links WHERE site=? AND original=? AND name=? AND dp=?',
                        (site,fields['af_c_id'],fields['c'],content)).fetchall()
    if len(rows)!=1:
        raise ValueError('no unambiguous pinned route')
    return rows[0][0]
