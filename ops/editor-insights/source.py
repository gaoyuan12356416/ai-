"""Read-only CPU collector. No secrets or source connections in the HTTP service."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, date, timedelta
from pathlib import Path
from functools import lru_cache
import json
import os
import re
import subprocess
import tempfile
import time

import duckdb

ROOT = Path(os.environ.get('EDITOR_INSIGHTS_ROOT','/mnt/data-disk/editor-insights'))
WORK = ROOT/'staging'
HISTORY = WORK/'history'
EFFECT_COLS = {
    'pk':'BIGINT','dt':'DATE','mid':'BIGINT','platform':'SMALLINT','uid':'INTEGER',
    'initiator':'INTEGER','app':'VARCHAR','product':'VARCHAR','optimizer':'VARCHAR',
    'event':'VARCHAR','adtype':'TINYINT','series':'VARCHAR','content':'VARCHAR','lang':'VARCHAR',
    'spent':'DECIMAL(20,2)','income':'DECIMAL(24,2)'
}
EFFECT_SELECT = """SELECT id,dt,CAST(resource_id AS UNSIGNED),platform,user_id,initiator,app_id,product,
 optimizer,event_type,ad_type,series_code,data_source_id,language,spend,af_revenue0
 FROM ads_custom_source_insight """
EFFECT_WHERE = """ data_source=6 AND (spend<>0 OR af_revenue0<>0)
 AND platform IN (0,1,3,6,9) """
KEYS = ','.join(list(EFFECT_COLS)[1:-2])
SUMS = 'sum(spent)::decimal(20,2) spent,sum(income)::decimal(24,2) income'
FACT = f'{KEYS},{SUMS}'


def log(*args):
    print(datetime.now().isoformat(timespec='seconds'),*args,flush=True)


def atomic_json(path, data):
    tmp = path.with_suffix('.new')
    tmp.write_text(json.dumps(data,ensure_ascii=False),encoding='utf-8')
    tmp.replace(path)


def connect(memory='1GB',threads=2):
    return duckdb.connect(config={'threads':threads, 'memory_limit':memory,
                                  'preserve_insertion_order':'false'})


@lru_cache(maxsize=1)
def credentials():
    lines = Path('/root/drama_material_service/.env').read_text().splitlines()
    values = {k:v.strip().strip('"').strip("'") for k, v in
              (s.split('=',1) for s in lines if s.startswith('ADMIN_MAPPING_MYSQL_') and '=' in s)}
    return values['ADMIN_MAPPING_MYSQL_USER'],values['ADMIN_MAPPING_MYSQL_PASSWORD']


def mysql(sql, seconds=22):
    if not re.match(r'^\s*SELECT\b',sql,re.I) or ';' in sql:
        raise ValueError('expected a single SELECT')
    user,pwd=credentials()
    args=['/usr/bin/mysql','--host=101.32.56.53','--port=63350','--user='+user,
          '--default-character-set=utf8mb4','-N','-B','--quick','--compress','--connect-timeout=5','kunlunads_dev']
    env=dict(os.environ,MYSQL_PWD=pwd,SQL_GATE_JOB_NAME='editor-insights',SQL_GATE_WAIT_TIMEOUT_SECONDS='90',
             SQL_GATE_EXEC_TIMEOUT_SECONDS=str(seconds+30))
    query=f"SELECT @@read_only; SET SESSION MAX_EXECUTION_TIME={int(seconds)*1000}; SET time_zone='+08:00'; START TRANSACTION READ ONLY; {sql}; COMMIT;"
    p=subprocess.run(args,input=query.encode(),env=env,capture_output=True,timeout=seconds+150)
    if p.returncode:
        msg=re.search(rb'ERROR [0-9]+|SQL_GATE_[A-Z_]+',p.stderr)
        raise RuntimeError('mysql '+(msg.group().decode() if msg else str(p.returncode)))
    if not p.stdout.startswith(b'1\n'):
        raise RuntimeError('unexpected read-only status')
    return p.stdout[2:]


def scalar(sql):
    return int(mysql(sql).strip())


def load_tab(db,raw,cols):
    with tempfile.TemporaryDirectory(dir=WORK) as folder:
        tmp=Path(folder)/'page.tsv'
        tmp.write_bytes(raw)
        db.execute('drop table if exists tab')
        if not raw:
            db.execute('create temp table tab ('+','.join(k+' '+t for k,t in cols.items())+')')
            return
        db.execute(f"""create temp table tab as select * from read_csv(?, delim='\\t',
           columns={cols!r}, header=false, quote='',escape='',auto_detect=false,
           nullstr='NULL', strict_mode=true,parallel=false)""",[str(tmp)])


def parquet(db,sql,path):
    temp=path.with_suffix('.tmp')
    db.execute(f"COPY ({sql}) TO '{temp}' (FORMAT PARQUET, COMPRESSION ZSTD)")
    temp.replace(path)


def effect_page(sql,out,limit=0,seconds=22):
    raw=mysql(sql,seconds)
    with connect('2500MB') as db:
        load_tab(db,raw,EFFECT_COLS)
        n,high=db.execute('select count(*),max(pk) from tab').fetchone()
        path=out(high if n==limit and n else None) if callable(out) else out
        parquet(db,'select '+FACT+' from tab group by all',path)
    return n,high


def collect_span(span):
    """Half-open PK windows with a resumable per-page cursor, even across large ID gaps."""
    start,stop=span
    last=start
    for old in sorted(HISTORY.glob(f'{start:012}-*.parquet')):
        _,lo,hi=map(int,old.stem.split('-'))
        if lo!=last or hi<=lo or hi>stop:
            raise ValueError('invalid historical checkpoint')
        last=hi
    limit=155000
    bound=stop
    failures=0
    while last<stop:
        path=lambda hi:HISTORY/f'{start:012}-{last:012}-{(hi or bound):012}.parquet'
        q=EFFECT_SELECT+f' FORCE INDEX(PRIMARY) WHERE id>{last} AND id<={bound} AND '+EFFECT_WHERE+f' ORDER BY id LIMIT {limit}'
        try:
            n,high=effect_page(q,path,limit)
        except (RuntimeError,subprocess.TimeoutExpired) as e:
            failures+=1
            if failures>4:
                raise
            log('range retry',last,bound,type(e).__name__,str(e)[:36])
            limit=max(20000,limit//2)
            bound=last+max(1,(bound-last)//2)
            time.sleep(2*failures)
            continue
        last=high if n==limit else bound
        bound=stop
        failures=0
    return start,stop


def bootstrap():
    WORK.mkdir(parents=True,exist_ok=True)
    HISTORY.mkdir(exist_ok=True)
    manifest=WORK/'history.json'
    if not manifest.exists():
        atomic_json(manifest,dict(ceiling=scalar("SELECT max(id) FROM ads_custom_source_insight"),
                                  started=str(datetime.now()),earliest=mysql('SELECT min(dt) FROM ads_custom_source_insight').decode().strip()))
    meta=json.loads(manifest.read_text())
    if meta.get('finished'):
        log('history already loaded')
        return
    top=meta['ceiling']
    width=42000000
    spans=[(x,min(x+width,top)) for x in range(0,top,width)]
    # Distribute new and old pages across workers; never open more than three gated sessions.
    ordered=spans[::-1]
    log('history',meta,'windows',len(spans))
    with ThreadPoolExecutor(3) as pool:
        futures=[pool.submit(collect_span,s) for s in ordered]
        errors=[]
        for ix,f in enumerate(futures):
            try:
                f.result()
            except Exception as e:
                log('failed',ordered[ix],type(e).__name__,str(e)[:120])
                errors.append(ordered[ix])
            if ix%5==0:
                log('windows',ix+1,len(spans))
    if errors:
        raise RuntimeError(f'{len(errors)} unfinished ranges; rerun to resume')
    meta['finished']=str(datetime.now())
    atomic_json(manifest,meta)
    log('history complete')


if __name__=='__main__':
    bootstrap()
