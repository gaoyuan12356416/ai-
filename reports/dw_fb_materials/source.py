"""Read a complete calendar month through the CPU FIFO SQL gate."""
import concurrent.futures
import datetime as dt
import logging
import os
import re
import subprocess
import time
from pathlib import Path

from catalog import CACHE, archive

APP = Path('/root/drama_material_service')
LOG = logging.getLogger('dw-fb')
TZ = dt.timezone(dt.timedelta(hours=8))
SENTINEL = b'90987021\n'


def env_values():
    result = {}
    for line in (APP / '.env').read_text().splitlines():
        key, _, val = line.partition('=')
        if key.startswith('ADMIN_MAPPING_MYSQL_') or key == 'DRAMA_SESSION_COOKIE_NAME':
            result[key] = val.strip().strip('"').strip("'")
    return result


def cli(auth=False):
    conf = env_values()
    cfg = {k.removeprefix('ADMIN_MAPPING_MYSQL_'): v for k, v in conf.items() if k.startswith('ADMIN_MAPPING_MYSQL_')}
    if (cfg['HOST'], cfg['PORT'], cfg['DATABASE']) != ('101.32.56.53', '63350', 'kunlunads_dev'):
        raise RuntimeError('invalid read endpoint')
    env = os.environ.copy()
    env.pop('SQL_GATE_BYPASS', None)
    env.update(MYSQL_PWD=cfg['PASSWORD'], SQL_GATE_JOB_NAME='dw-fb-membership' if auth else 'dw-fb-daily',
               SQL_GATE_WAIT_TIMEOUT_SECONDS='10' if auth else '80', SQL_GATE_RETRY_DELAYS_SECONDS='')
    args = ['/usr/bin/mysql','-h',cfg['HOST'],'-P',cfg['PORT'],'-u',cfg['USER'],
            '--default-character-set=utf8mb4','--connect-timeout=5','--quick','--skip-reconnect','-N','-B']
    if not auth:
        args.append('--compress')
    args.append(cfg['DATABASE'])
    return args, env


def mysql(sql, *, auth=False, ms=23000):
    args, env = cli(auth)
    req = ("SELECT @@read_only; SET SESSION max_execution_time=%d; "
           "SET SESSION TRANSACTION ISOLATION LEVEL REPEATABLE READ; "
           "START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY;\n%s;\n"
           "ROLLBACK;SELECT 90987021;\n") % (ms, sql)
    proc = subprocess.run(args, input=req.encode(), env=env, capture_output=True, timeout=20 if auth else 360)
    raw = proc.stdout
    if proc.returncode or not raw.startswith(b'1\n') or not raw.endswith(SENTINEL):
        error = re.search(rb'ERROR (\d+)', proc.stderr)
        raise RuntimeError('read failed %s' % (error[1].decode() if error else proc.returncode))
    return raw[2:-len(SENTINEL)]


def spend(day, split):
    breaks = ['act_1'+str(x) for x in range(10)]+['act_'+str(x) for x in range(2,10)]
    if split:
        breaks = [s+str(x) for s in breaks for x in [0,3,6]]
    queries = []
    for lo, hi in zip(['']+breaks, breaks+[None]):
        if not hi:
            cond = "ad_account_id>='%s'" % lo
        elif not lo:
            cond = "(ad_account_id IS NULL OR ad_account_id<'%s')" % hi
        else:
            cond = "ad_account_id>='%s' AND ad_account_id<'%s'" % (lo, hi)
        queries.append("SELECT id,ad_account_id,ROUND(spend*100) FROM ads_facebook_insights "
                       "FORCE INDEX(cdas) WHERE dt='%s' AND category=2 AND spend>0 AND %s" % (day,cond))
    return ';\n'.join(queries)


def day_sql(day, kind, split=False):
    day = dt.date.fromisoformat(day).isoformat()
    if kind == 's':
        return spend(day, split)
    if kind == 'r':
        table, day = 'ads_app_revenues FORCE INDEX(dt)', day.replace('-','')
        sql = ("SELECT ad_id,campaign_id,ROUND(COALESCE(revenue_iaa_d0,0)*100),"
               "ROUND(COALESCE(revenue_iap_d0,0)*100),COALESCE(users,0),COALESCE(purchase_d0_count,0) "
               "FROM %s WHERE dt='%s' AND ad_id REGEXP '^[0-9]+$' AND campaign_id REGEXP '^[0-9]+$'") % (table,day)
    else:
        table = 'ads_custom_source_insight FORCE INDEX(stats_date)'
        sql = ("SELECT DISTINCT campaign_id FROM %s WHERE dt='%s' AND "
               "TRIM(app_id) IN ('[w2a]drama-double','Dramawave') AND platform IN (0,3) "
               "AND data_source_id<>'' AND campaign_id<>0") % (table,day)
    if not split:
        return sql
    limits = mysql("SELECT MIN(id),MAX(id) FROM %s WHERE dt='%s'" % (table,day)).split()
    if b'NULL' in limits:
        return sql
    lo, hi = map(int, limits)
    step = (hi - lo)//8 + 1
    return ';\n'.join(sql+' AND id>=%d AND id<%d' % (i,i+step) for i in range(lo,hi+1,step))


def pull(work):
    day, kind = work
    for attempt in range(3):
        try:
            start = time.monotonic()
            data = mysql(day_sql(day, kind, attempt > 0))
            if not data and day < dt.datetime.now(TZ).date().isoformat():
                raise RuntimeError('empty closed day')
            if not data and (CACHE / (day+'.'+kind+'.gz')).exists():
                raise RuntimeError('empty replacement')
            archive(CACHE / (day+'.'+kind+'.gz'), data)
            LOG.info('read %s %s rows=%d in %.1fs',day,kind,data.count(b'\n'),time.monotonic()-start)
            return
        except (OSError, RuntimeError, subprocess.TimeoutExpired) as e:
            LOG.warning('retry %s %s %s',day,kind,type(e).__name__)
            if attempt == 2:
                raise
            time.sleep(2+attempt*3)


def collect(days):
    CACHE.mkdir(parents=True,exist_ok=True)
    with concurrent.futures.ThreadPoolExecutor(2) as pool:
        list(pool.map(pull, [(d,k) for d in reversed(days) for k in 'sra']))


def chunks(values, size):
    for start in range(0,len(values),size):
        yield values[start:start+size]


def find_ads(keys):
    # Keep IN lists under the range optimizer threshold for the ad_id index.
    for part in chunks(keys, 24000):
        for size in [2400, 600]:
            statements = []
            for group in chunks(part, size):
                selected = ','.join("'%d'" % int(k) for k in group)
                statements.append("SELECT ad_id,ad_account_id,CASE WHEN is_notlocal=1 "
                    "AND LOWER(LEFT(ad_name,6))='short_' AND INSTR(LOWER(campaign_name),'_dramawave_')>0 "
                    "THEN CONCAT(campaign_id,CHAR(31),IFNULL(creative_id,''),CHAR(31),ad_name) ELSE '-' END "
                    "FROM ads_facebook_auto_created_data FORCE INDEX(ads_facebook_auto_created_data_ad_id) "
                    "WHERE ad_id IN ("+selected+")")
            try:
                yield mysql(';\n'.join(statements), ms=16000)
                break
            except RuntimeError:
                if size == 600:
                    raise


def drama_details(ids):
    result = {}
    for part in chunks(sorted(ids), 600):
        if any(not re.fullmatch('[A-Za-z0-9]+', k) for k in part):
            raise ValueError('invalid content identifier')
        sql = ("SELECT content_id,series_code,HEX(name),language FROM ads_drama_info "
               "WHERE app_id=1479 AND content_id IN ('"+"','".join(part)+"')")
        for line in mysql(sql).decode().splitlines():
            cid, series, encoded, language = line.split('\t')
            if cid in ids:
                result[cid] = [series, bytes.fromhex(encoded).decode(), language]
    return result
