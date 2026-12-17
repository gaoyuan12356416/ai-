"""Manual CPU readback for one UTC day. Totals for provisional and settled feeds stay separate."""
from collections import Counter
from contextlib import closing
from datetime import datetime,timedelta,timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import public_link_ids as ids

ENV='/root/drama_material_service/.env'


def query(sql):
    cfg={}
    for line in Path(ENV).read_text().splitlines():
        if line.startswith('ADMIN_MAPPING_MYSQL_') and '=' in line:
            k,v=line.split('=',1)
            cfg[k]=v.strip().strip('"').strip("'")
    if (cfg['ADMIN_MAPPING_MYSQL_HOST'],cfg['ADMIN_MAPPING_MYSQL_PORT'])!=('101.32.56.53','63350'):
        raise ValueError('read endpoint mismatch')
    cmd=['/usr/bin/mysql.real','--protocol=TCP','-h','101.32.56.53','-P','63350',
         '-u',cfg['ADMIN_MAPPING_MYSQL_USER'],'--connect-timeout=4','-B','-r','-N',
         '--default-character-set=utf8mb4','kunlunads_dev']
    def run(text):
        result=subprocess.run(cmd,input=text,env=dict(os.environ,MYSQL_PWD=cfg['ADMIN_MAPPING_MYSQL_PASSWORD']),
                              capture_output=True,text=True,timeout=24)
        if result.returncode:raise RuntimeError('readback unavailable')
        return result.stdout.splitlines()
    if run('SELECT @@read_only;')!=['1']:raise ValueError('replica required')
    result=run('SELECT @@read_only; SET SESSION MAX_EXECUTION_TIME=11000; SET SESSION time_zone="+00:00"; '+sql+';')
    if result.pop(0)!='1':raise ValueError('read endpoint changed')
    if len(result)>=50001:raise ValueError('window overflow')
    return [json.loads(r) for r in result]


def readback(day):
    with closing(ids.reader()) as db:
        since=int(db.execute("SELECT value FROM meta WHERE key='activate'").fetchone()[0])
    utc=datetime.strptime(day,'%Y-%m-%d').replace(tzinfo=timezone.utc)
    start,stop=max(int(utc.timestamp()),since),int((utc+timedelta(days=1)).timestamp())
    if start>=stop:raise ValueError('day before switch')
    for site in ('2116','2310','2250','2284'):
        for table in ('ads_facebook_page_insight','ads_drama_bills_t0','ads_drama_bills'):
            if table=='ads_facebook_page_insight':
                sql=f"""SELECT json_object('campaign_id',campaign_id,'campaign',campaign,'adset_id',adset_id,
                        'ad_id',ad_id,'clicks',clicks,'installs',installs,'updated',CAST(updated_at AS CHAR))
                    FROM kunlunads_dev.{table} FORCE INDEX(sd)
                    WHERE site_id='{site}' AND dt='{day}' AND {ids.blank_sql()} LIMIT 50001"""
            else:
                sql=f"""SELECT json_object('campaign_id',campaign_id,'campaign',campaign,'adset_id',adset_id,
                         'ad_id',ad_id,'event',event_name,'tag',right(adset,29),'channel',af_channel)
                    FROM kunlunads_dev.{table} FORCE INDEX(idx_site_event_time)
                    WHERE site_id='{site}' AND event_time>={start} AND event_time<{stop}
                    AND event_name IN ('install','af_purchase','ad_revenue','refund') AND {ids.blank_sql()} LIMIT 50001"""
            rows=query(sql)
            candidates=ids.fetch(site,(r.get('campaign_id') for r in rows))
            stats=Counter()
            if site=='2284':
                # The insight table stores the first 32 characters of long manual YT IDs.
                with closing(ids.reader()) as db:
                    for row in rows:
                        key=str(row.get('campaign_id') or '')
                        if key in candidates or len(key)!=32:continue
                        match=db.execute("SELECT public FROM links WHERE site='2284' AND alias=? AND length(public)>32",(key,)).fetchone()
                        if match:
                            candidates[key]=ids.fetch(site,[match[0]])[match[0]]
            for row in rows:
                key=row.get('campaign_id')
                if key in ids.GENERIC.get(site,{}):
                    stats['generic']+=1
                    stats['generic_clicks']+=int(row.get('clicks') or 0)
                    continue
                if key not in candidates:continue
                hit=candidates[key]
                if str(row.get('campaign') or '') not in ids.BLANK:
                    if hit[0]!=key:stats['unexpected_name']+=1
                    continue
                restored=ids.restore(dict(row,site_id=site,date=day),hit)
                alias=site=='2284' and len(hit[0])>32 and hit[0][:32]==key
                if alias:stats['storage_alias']+=1
                if restored['campaign_id']!=hit[0] or (site=='2250' and restored['campaign']!=hit[1]) or (
                        site=='2310' and (restored['adset_id'],restored['ad_id'])!=hit[2:4]):
                    stats['unresolved']+=1
                    continue
                stats['matched']+=1
                stats['remapped']+=int(hit[0]!=key and not alias)
                if row.get('event'):
                    stats[row['event']]+=1
                    stats['tagged']+=int(str(row.get('tag') or '').startswith(('-tl2-','-yl2-')))
                else:
                    for k in ('clicks','installs'):stats[k]+=int(row[k] or 0)
            print(json.dumps(dict(site=site,day=day,feed=table,checked_groups=len(rows),
                                  state='receipt' if stats['matched'] else 'pending',stats=stats)),flush=True)


if __name__=='__main__':
    readback(sys.argv[1] if len(sys.argv)>1 else datetime.now(timezone.utc).strftime('%Y-%m-%d'))
