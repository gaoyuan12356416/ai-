"""Incremental, restartable catalogue mirror. Only the collector talks to Kunlun."""
from datetime import datetime
import json
import time

from source import WORK, connect, mysql, load_tab, parquet, log, scalar

CAT = WORK/'catalog'
I='BIGINT'
T='VARCHAR'
MATERIAL = ("ads_custom_source",
 """id,user_id,initiator,IF(created_at<'1970-01-01',NULL,date(created_at)),product,language,
 data_source_id,category,type,hex(name),hex(tag_name)""",
 dict(mid=I,uid='INTEGER',initiator='INTEGER',made='DATE',product=T,lang=T,content=T,cat=T,
      kind='INTEGER',name_hex=T,tags_hex=T),
 " AND data_source=6", 60000,
 "select * exclude(name_hex,tags_hex), decode(unhex(name_hex)) as matname,decode(unhex(tags_hex)) as tags from tab")
DRAMA = ("ads_drama_info",
 "id,app_id,content_id,series_code,hex(name),drama_status,resource_round,operator,optimizer",
 dict(pk=I,appkey=I,content=T,series=T,title_hex=T,drama_status=T,resource_round=T,op=T,owner=T),
 "", 80000, "select * exclude(title_hex),decode(unhex(title_hex)) as title from tab where content<>''")
TAGS = ("resource_tags","id,source_id,product,tag_name",
        dict(pk=I,mid=I,product=T,tag=T),"",130000,"select * from tab")
VIOLATIONS = ("ads_facebook_violations","",dict(vid=I,dt='DATE',direct=I,orig=I,via=I,appkey=I),
              "",6000,"select * from tab")


def violations(lo,hi):
    # Match indexed varchar ad IDs as strings. Preserve the violation PK across retries and joins.
    return f"""SELECT v.id,date(v.created_at),
 max(if(s.source_type=3 and s.source_id regexp '^[0-9]{{1,12}}$',s.source_id,null)),
 max(if(a.original_source_id regexp '^[0-9]{{1,12}}$',a.original_source_id,null)),
 max(if(b.source_type=3 and b.source_id regexp '^[0-9]{{1,12}}$',b.source_id,null)),
 max(if(a.product regexp '^[0-9]{{1,10}}$',a.product,null))
 FROM ads_facebook_violations v FORCE INDEX(PRIMARY)
 LEFT JOIN ads_source s ON s.id=v.source_id
 LEFT JOIN ads_facebook_auto_created_data a FORCE INDEX(ads_facebook_auto_created_data_ad_id)
 ON a.ad_id=cast(v.ad_id as char charset utf8mb4) collate utf8mb4_unicode_ci and v.ad_id>0
 LEFT JOIN ads_source b ON b.id=if(a.source_id regexp '^[0-9]{{1,12}}$',cast(a.source_id as unsigned),0)
 WHERE v.id>{lo} and v.id<={hi} AND v.created_at>='2024-09-01'
 AND (v.issues_info regexp '"global"[[:space:]]*:[[:space:]]*[{{][[:space:]]*"'
 OR (v.issues_info like '%2490468%' and v.issues_info regexp '"level"[[:space:]]*:[[:space:]]*"AD"'
 and v.issues_info not regexp '"level"[[:space:]]*:[[:space:]]*"(AD_SET|ACCOUNT|CAMPAIGN|PAGE)"'))
 GROUP BY v.id,v.created_at"""


def fetch(db,sql,cols):
    for i in range(3):
        try:
            load_tab(db,mysql(sql,seconds=42),cols)
            return
        except (RuntimeError,TimeoutError) as e:
            log('retry catalogue',type(e).__name__,str(e)[:55])
            if i==2:
                raise
            time.sleep(3+i)


def mirror(db,key,spec,rotate):
    table,fields,cols,condition,size,convert=spec
    top=scalar(f"SELECT max(id) from {table}")
    folder=CAT/key
    folder.mkdir(exist_ok=True)
    checkpoints={}
    for path in sorted(folder.glob('*.parquet')):
        lo,hi=map(int,path.stem.split('-'))
        if lo in checkpoints:
            # A crash after publishing an extended tail may leave its shorter predecessor.
            checkpoints[lo].unlink()
        checkpoints[lo]=path
    done=list(checkpoints.values())
    # Closed ranges are immutable checkpoints. Refresh the tip and rotate a closed range
    # every hour to incorporate corrections without bulk downloads or UPDATE cursors.
    def read(lo,hi,tail=False):
        if key=='violations':
            hi=min(hi,lo+size)
            fetch(db,violations(lo,hi),cols)
        else:
            limit=f" ORDER BY id LIMIT {size}" if tail else ''
            fetch(db,f"SELECT {fields} FROM {table} FORCE INDEX(PRIMARY) WHERE id>{lo} AND id<={hi}"+condition+limit,cols)
            n,last=db.execute(f"select count(*),max({next(iter(cols))}) from tab").fetchone()
            if tail and n==size:
                hi=last
        parquet(db,convert,folder/f'{lo:012}-{hi:012}.parquet')
        return hi
    last=0
    if done:
        lo,last=map(int,done[-1].stem.split('-'))
        if last>top:
            raise RuntimeError(key+' source watermark moved backwards')
        if rotate:
            if len(done)>1:
                other=done[int(time.time()//3600)%(len(done)-1)]
                read(*map(int,other.stem.split('-')))
            if last-lo<size or last==top:
                # Extend small hourly tails before opening another file.
                end=read(lo,top,True)
                if end>last:
                    done[-1].unlink()
                    last=end
                elif end<last:
                    (folder/f'{lo:012}-{end:012}.parquet').unlink()
                    read(lo,last)
            else:
                read(lo,last)
    ix=0
    while last<top:
        last=read(last,top,True)
        ix+=1
        if ix%10==0:
            log(key,ix,last,top)
    log('catalogue',key,top)


def collect(rotate=True):
    CAT.mkdir(parents=True,exist_ok=True)
    with connect() as db:
        for key,sql,cols in [
            ('users','SELECT id,name FROM admin_users',dict(uid='INTEGER',uname=T)),
            ('apps',"SELECT id,if(name like 'W2aPage[%]%' and json_valid(landing_app) and json_length(if(json_valid(landing_app),landing_app,'{}'))=1,concat('[w2a]',json_unquote(json_extract(json_extract(if(json_valid(landing_app),landing_app,'{}'),'$.*'),'$[0]'))),name),ads_app_id FROM ads_apps_setting",dict(appkey=I,appname=T,parent=I))
        ]:
            fetch(db,sql,cols)
            parquet(db,'select * from tab',CAT/(key+'.parquet'))
        failures=[]
        for key,spec in [('material',MATERIAL),('drama',DRAMA),('violations',VIOLATIONS),('tags',TAGS)]:
            try:
                mirror(db,key,spec,rotate)
            except Exception as e:
                log('failed',key,type(e).__name__,str(e)[:95])
                failures.append(key)
        if failures:
            raise RuntimeError('unfinished '+','.join(failures))
    log('catalogue complete')


if __name__=='__main__':
    collect(False)
