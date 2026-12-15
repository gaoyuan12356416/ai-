"""Private B report assets. MySQL holds metadata, leases and per-account imports."""
from contextlib import closing, contextmanager
import hashlib
import json
import logging
import re
import secrets
import sqlite3
import threading
import time

from catalog import ROOT
from source import APP

LOG = logging.getLogger('dw-fb.assets')
WORKERS = threading.BoundedSemaphore(2)
ID = re.compile(r'814[0-9]{10}')
KEY = re.compile(r'private/dw-fb-materials/[a-f0-9]{32}\.mp4')
SCHEMA = ("""
CREATE TABLE IF NOT EXISTS dw_fb_material_assets (
 asset_id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
 identity_hash BINARY(32) NOT NULL UNIQUE,
 report_mid BIGINT UNSIGNED NOT NULL, ad_id VARCHAR(24) NOT NULL,
 source_video VARCHAR(24) NOT NULL, expected_video VARCHAR(24) NOT NULL, creative_id VARCHAR(24) NOT NULL,
 content_id VARCHAR(256) NOT NULL, series_id VARCHAR(64) NOT NULL, title TEXT NOT NULL,
 lang VARCHAR(48) NOT NULL, name TEXT NOT NULL,
 state VARCHAR(16) NOT NULL DEFAULT 'queued', error_code VARCHAR(20) NOT NULL DEFAULT '',
 lease CHAR(32) DEFAULT NULL, lease_until DATETIME DEFAULT NULL,
 posted_video VARCHAR(24) DEFAULT NULL, quality VARCHAR(4) DEFAULT NULL,
 cos_key VARCHAR(160) DEFAULT NULL UNIQUE, sha256 CHAR(64) DEFAULT NULL,
 size_bytes BIGINT UNSIGNED DEFAULT NULL, width INT DEFAULT NULL, height INT DEFAULT NULL,
 duration DECIMAL(12,3) DEFAULT NULL, has_audio TINYINT DEFAULT NULL,
 created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
 updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
 INDEX lookup_video (posted_video), INDEX lookup_ad (ad_id)
) ENGINE=InnoDB AUTO_INCREMENT=8140000000000 DEFAULT CHARSET=utf8mb4""", """
CREATE TABLE IF NOT EXISTS dw_fb_material_access (
 asset_id BIGINT UNSIGNED NOT NULL, actor_hash BINARY(32) NOT NULL,
 first_access TIMESTAMP DEFAULT CURRENT_TIMESTAMP, last_access TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
 PRIMARY KEY (asset_id,actor_hash), INDEX actor_idx (actor_hash,last_access)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4""")


class AssetError(Exception):
    def __init__(self, message, status=409):
        super().__init__(message)
        self.status = status


def config():
    cfg = {}
    for line in (APP/'.env').read_text().splitlines():
        k, _, v = line.partition('=')
        if k.startswith(('AD_CONTROL_ACTION_LOG_MYSQL_', 'COS_')) or k=='AD_CONTROL_ACTION_LOG_DB_NAME':
            cfg[k] = v.strip().strip('"').strip("'")
    if (cfg.get('AD_CONTROL_ACTION_LOG_DB_NAME')!='ads_ai'
            or cfg.get('AD_CONTROL_ACTION_LOG_MYSQL_PORT')!='63353'
            or cfg.get('COS_BUCKET')!='ads-ai-1306474899' or cfg.get('COS_REGION')!='ap-hongkong'):
        raise RuntimeError('Unexpected asset destination')
    return cfg


@contextmanager
def sql():
    import pymysql
    e = config()
    opts = {k:e['AD_CONTROL_ACTION_LOG_MYSQL_'+k.upper()] for k in ('host','user','password')}
    with closing(pymysql.connect(**opts,port=int(e['AD_CONTROL_ACTION_LOG_MYSQL_PORT']),database='ads_ai',
                                  charset='utf8mb4',connect_timeout=5,read_timeout=10,write_timeout=10,
                                  cursorclass=pymysql.cursors.DictCursor)) as cn:
        with cn.cursor() as cur:
            yield cur
        cn.commit()


def install():
    with sql() as cur:
        for statement in SCHEMA:
            cur.execute(statement)
        cur.execute('SELECT asset_id,identity_hash,cos_key,lease,posted_video FROM dw_fb_material_assets LIMIT 0')
        cur.execute('SELECT asset_id,actor_hash FROM dw_fb_material_access LIMIT 0')


def digest(parts):
    return hashlib.sha256(json.dumps(parts,ensure_ascii=False,separators=(',',':')).encode()).digest()


def owner(actor):
    if not actor.get('tenant_key') or not actor.get('user_id'):
        raise AssetError('请重新登录',401)
    return digest([actor['tenant_key'],str(actor['user_id'])])


def selection(values, root=ROOT):
    """Resolve only a current report reference, never a user-supplied media URL."""
    mid,ad,vid = (str(values.get(k,'')) for k in ('mid','ad','video'))
    if (not re.fullmatch('[1-9][0-9]{0,15}',mid) or not re.fullmatch('[1-9][0-9]{4,22}',ad)
            or (vid and not re.fullmatch('[1-9][0-9]{4,22}',vid))):
        raise AssetError('广告编号无效',400)
    with closing(sqlite3.connect('file:'+str(root/'report.sqlite')+'?mode=ro&immutable=1',uri=True)) as db:
        row = db.execute('SELECT cid,series,title,lang,name,ref FROM material WHERE mid=?',(mid,)).fetchone()
        if row:
            cid,series,title,lang,name,raw = row
            refs = [json.loads(raw)]
            if [str(refs[0][i] or '') for i in (0,2)] != [ad,vid]:
                refs = [json.loads(r) for r, in db.execute(
                    """SELECT ref FROM lookup WHERE kind='ad' AND value=? AND mid=? AND ref<>''""",(ad,mid))]
            for ref in refs:
                if str(ref[0])==ad and str(ref[2] or '')==vid:
                    key = digest([cid,name,ad,vid,str(ref[3] or ''),str(ref[1] or '')])
                    return (key,mid,ad,str(ref[1] or ''),vid,str(ref[3] or ''),cid,series,title,lang,name)
    raise AssetError('所选广告已更新，请刷新报表再试')


def prepare(values, actor):
    item = selection(values)
    with sql() as cur:
        cur.execute("""INSERT INTO dw_fb_material_assets
            (identity_hash,report_mid,ad_id,source_video,expected_video,creative_id,content_id,series_id,title,lang,name)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
            ON DUPLICATE KEY UPDATE asset_id=LAST_INSERT_ID(asset_id),
            state=IF(state='failed','queued',state)""",item)
        aid = str(cur.lastrowid)
        if not ID.fullmatch(aid):
            raise RuntimeError('asset namespace')
        cur.execute("""INSERT INTO dw_fb_material_access(asset_id,actor_hash) VALUES(%s,%s)
                       ON DUPLICATE KEY UPDATE last_access=CURRENT_TIMESTAMP""",(aid,owner(actor)))
    return status(aid,actor)


def lookup(aid,actor):
    if not ID.fullmatch(str(aid)):
        raise AssetError('素材编号无效',400)
    with sql() as cur:
        cur.execute("""SELECT a.*, (a.lease_until IS NULL OR a.lease_until < UTC_TIMESTAMP()) expired
              FROM dw_fb_material_assets a JOIN dw_fb_material_access g ON a.asset_id=g.asset_id
              WHERE a.asset_id=%s AND g.actor_hash=%s""",(aid,owner(actor)))
        row = cur.fetchone()
    if not row:
        raise AssetError('请从 B 组报表重新选择素材',404)
    return row


def ready(aid,actor):
    row = lookup(aid,actor)
    if row['state']!='ready' or not KEY.fullmatch(row['cos_key'] or ''):
        raise AssetError('素材暂不可用，请重新准备')
    return row


def metadata(row):
    return dict(material_id=str(row['asset_id']),material_name=row['name'],content_id=row['content_id'],
                language=row['lang'] or 'und',drama_name=row['title'],duration_seconds=float(row['duration']),
                quality=row['quality'],width=row['width'],height=row['height'],has_audio=bool(row['has_audio']))


def status(aid,actor):
    row = lookup(aid,actor)
    if row['state']=='ready':
        return dict(id=aid,state='ready',material=metadata(row))
    if row['state']=='failed':
        reason = {'preview':'该广告预览没有可核对的完整视频，请尝试其他广告。',
                  'quota':'Facebook 授权或额度暂不可用，请稍后重试。',
                  'media':'视频不完整或无法播放，请尝试其他广告。'}
        raise AssetError(reason.get(row['error_code'],'素材转存失败，请稍后重试。'))
    if row['expired'] and WORKERS.acquire(blocking=False):
        try:
            threading.Thread(target=run,args=(row,),daemon=True).start()
        except BaseException:
            WORKERS.release()
            raise
    return dict(id=aid,state='working' if row['state']=='working' else 'queued')


def run(row):
    aid,lease = row['asset_id'],secrets.token_hex(16)
    try:
        from transfer import transfer
        from preview import PreviewError, StopBatch
        with sql() as cur:
            cur.execute("""UPDATE dw_fb_material_assets SET lease=%s, lease_until=UTC_TIMESTAMP()+INTERVAL 3 MINUTE,
                           state='working', error_code='' WHERE asset_id=%s AND state IN ('queued','working')
                           AND (lease_until IS NULL OR lease_until < UTC_TIMESTAMP())""",(lease,aid))
            if not cur.rowcount:
                return
        renewed = time.monotonic()

        def heartbeat():
            nonlocal renewed
            if time.monotonic()-renewed>40:
                with sql() as cur:
                    cur.execute("""UPDATE dw_fb_material_assets SET lease_until=UTC_TIMESTAMP()+INTERVAL 3 MINUTE
                                WHERE asset_id=%s AND lease=%s""",(aid,lease))
                    if cur.rowcount!=1:
                        raise RuntimeError('lost lease')
                renewed=time.monotonic()

        try:
            result = transfer(row,heartbeat)
        except Exception as exc:
            code = ('quota' if isinstance(exc,StopBatch) else 'preview' if isinstance(exc,PreviewError)
                    else 'media' if isinstance(exc,ValueError) else 'transfer')
            LOG.warning('asset %s failed %s %s',aid,code,type(exc).__name__)
            with sql() as cur:
                cur.execute("""UPDATE dw_fb_material_assets SET state='failed',error_code=%s,lease=NULL,lease_until=NULL
                    WHERE asset_id=%s AND lease=%s""",(code,aid,lease))
            return
        with sql() as cur:
            cur.execute("""UPDATE dw_fb_material_assets SET posted_video=%s,quality=%s,cos_key=%s,sha256=%s,
                        size_bytes=%s,width=%s,height=%s,duration=%s,has_audio=%s,state='ready',lease=NULL,
                        lease_until=NULL WHERE asset_id=%s AND lease=%s""",(*result,aid,lease))
            if cur.rowcount!=1:
                raise RuntimeError('lost lease')
        LOG.info('asset %s ready %s',aid,result[1])
    except Exception as exc:
        LOG.error('asset %s interrupted %s',aid,type(exc).__name__)
    finally:
        WORKERS.release()
