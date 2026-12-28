"""Lease only private batch downloads to our HK nodes. Never export platform credentials."""
import base64
import hashlib
import hmac
import json
import logging
import os
from pathlib import Path
import re
import time

from ai_video_editing import batch_frames, catalog_imports, cloud_media, cloud_uploads, source_jobs
from ai_video_editing.runtime import check, ident, MAX_BYTES, packed

LOG = logging.getLogger(__name__)
PREFIX = '["clip-batches:%'


def authenticate(headers):
    node = headers.get('X-Clip-Node', '')
    token = headers.get('Authorization', '')
    configured = os.getenv('CLIP_MEDIA_KEYS')
    check(configured and re.fullmatch('hk[12]', node) and token.startswith('Bearer '),
          'worker_auth', '节点未授权', 401)
    digest = hashlib.sha256(token[7:].encode()).hexdigest()
    expected = json.loads(Path(configured).read_text()).get(node)
    check(expected and hmac.compare_digest(expected, digest), 'worker_auth', '节点未授权', 401)
    return node


def claim(rt, cat, node, preferred='', keys=()):
    now = time.time()
    placeholders = ','.join('?' for _ in keys) or "NULL"
    with rt.db(True) as db:
        row = db.execute(f"""SELECT * FROM catalog_imports WHERE owner LIKE ?
          AND product='dramawave' AND status='queued' AND attempts<2
          ORDER BY CASE WHEN owner=? AND source_key IN ({placeholders}) THEN 0 ELSE 1 END,
          created,episode LIMIT 1""", (PREFIX, preferred, *keys)).fetchone()
        if not row:
            return {}
        lease = ident(node)
        db.execute("""UPDATE catalog_imports SET status='downloading',stage='resolving',lease=?,
            expires=?,attempts=attempts+1,updated=?,started=?,bytes=0,total=0,speed=0
            WHERE id=?""", (lease, now+180, now, now, row['id']))
    job = dict(row, lease=lease)
    try:
        rows = cat.episodes(job['product'], job['source_key'], private=True)['items']
        ep = next(r for r in rows if r['number'] == job['episode'])
        title = f"{ep['name']} · 第 {job['episode']} 集"
        series = f"{catalog_imports.PRODUCTS[job['product']]} · {ep['name']} · {ep['language']}"[:180]
        timings = dict(node=node, queue_ms=round((now-job['created'])*1000),
                       resolve_ms=round((time.time()-now)*1000), series=series)
        with rt.db(True) as db:
            check(db.execute("""UPDATE catalog_imports SET title=?,timings=?,stage='downloading'
                WHERE id=? AND lease=? AND status='downloading'""",
                (title, packed(timings), job['id'], lease)).rowcount, 'lost', '任务已经转交', 409)
        return dict(id=job['id'], lease=lease, url=ep['url'])
    except Exception:
        release(rt, job)
        raise


def release(rt, job):
    # Only a node that explicitly returned its own active lease can requeue it.
    with rt.db(True) as db:
        db.execute("""UPDATE catalog_imports SET status='queued',stage='queued',lease='',expires=0,
            updated=?,speed=0 WHERE id=? AND lease=? AND status='downloading'""",
                   (time.time(), job['id'], job['lease']))


def object_info(cloud, job, body, sign=False):
    cloud.configured()
    digest, md5, size = (body.get(k) for k in ('sha256', 'md5', 'size'))
    check(re.fullmatch('[0-9a-f]{64}', digest or '') and re.fullmatch('[0-9a-f]{32}', md5 or '')
          and type(size) is int and 0 < size <= MAX_BYTES, 'manifest', '原片标识无效')
    scope = hashlib.sha256(job['owner'].encode()).hexdigest()[:32]
    key = cloud_uploads.PREFIX + f'batches/{scope}/{digest}/source.mp4'
    args = dict(Bucket=cloud.bucket, Key=key)
    try:
        head = {k.lower(): v for k,v in cloud.client.head_object(**args).items()}
    except Exception as exc:
        if not sign or cloud_uploads.status_code(exc) != 404:
            raise
        headers = {'Content-MD5': base64.b64encode(bytes.fromhex(md5)).decode('ascii'),
                   'Content-Type': 'video/mp4', 'x-cos-acl': 'private', 'x-cos-meta-sha256': digest,
                   'x-cos-forbid-overwrite': 'true', 'x-cos-psize-min': str(size), 'x-cos-psize-max': str(size)}
        url = cloud.client.get_presigned_url(**args, Method='PUT', Expired=600, Headers=headers)
        return dict(url=cloud_media.validate_url(url), headers=headers)
    check(head.get('x-cos-meta-sha256') == digest and int(head.get('content-length', 0)) == size
          and head.get('etag','').strip('"').lower() == md5, 'object_invalid', '原片校验不符', 409)
    acl = cloud.client.get_object_acl(**args)
    grants = acl.get('AccessControlList', {}).get('Grant', [])
    if isinstance(grants, dict):
        grants = [grants]
    check(grants and all(not p.get('Grantee', {}).get('URI')
          and p.get('Grantee', {}).get('Type', '').lower() != 'group' for p in grants),
          'object_not_private', '原片权限不符', 409)
    if sign:
        return dict(stored=True)
    return dict(bucket=cloud.bucket, key=key, size=size, etag=head['etag'])


def finish(rt, job, body, cache):
    obj = object_info(rt.cloud, job, body)
    meta = {k: body['meta'].get(k) for k in
            ('width','height','display_width','display_height','duration_ms','has_audio')}
    check(type(meta['has_audio']) is bool and
          all(type(meta[k]) is int and 0 < meta[k] <= 86400000 for k in meta if k != 'has_audio')
          and max(meta['width'],meta['height']) <= 16384, 'probe', '原片信息无效')
    meta['_cos'] = obj
    timings = json.loads(job['timings'])
    series = timings.pop('series')
    timings.update(download_ms=int(body['download_ms']), validate_ms=int(body['validate_ms']))
    if cache.exists():
        try:
            data = json.loads(cache.read_bytes())
            if data.get('sha256') == body['sha256'] and data.get('duration') == meta['duration_ms']:
                timings['preprocess_ms'] = int(data['preprocess_ms'])
        except (KeyError, ValueError, OSError, AttributeError):
            pass
    with rt.db(True) as db:
        args = (job['owner'], job['title'][:230]+'.mp4', series, job['episode'], body['sha256'])
        previous = db.execute("""SELECT id FROM assets WHERE owner=? AND name=? AND series=?
                             AND episode=? AND sha256=?""", args).fetchone()
        aid = previous[0] if previous else ident('aa')
        if not previous:
            db.execute('INSERT INTO assets VALUES(?,?,?,?,?,?,?,?)', (aid, *args, packed(meta), time.time()))
        changed = db.execute("""UPDATE catalog_imports SET status='ready',stage='ready',asset_id=?,
                bytes=?,total=?,speed=0,error='',updated=?,timings=?,lease='',expires=0
                WHERE id=? AND lease=? AND status='downloading'""",
                (aid,obj['size'],obj['size'],time.time(),packed(timings),job['id'],job['lease'])).rowcount
        check(changed, 'lost', '任务已转交', 409)
        if 'preprocess_ms' in timings:
            try:
                cache.replace(batch_frames.cache_file(rt, aid))
            except OSError:
                LOG.warning("Frame cache unavailable %s", aid)
    try:
        tenant, user = json.loads(job['owner'])
        source_jobs.enqueue(rt, dict(tenant_key=tenant, user_id=user), aid)
    except Exception as exc:
        # Normal polling enqueues again by fingerprint if this hint is missed.
        LOG.warning("Deferred analysis %s %s", aid, type(exc).__name__)
    return dict(ready=True)


def dispatch(coord, node, body):
    rt = coord.rt
    action = body.get('action')
    if action == 'claim':
        if coord.stop.is_set():
            return {}
        preferred, keys = '', []
        if os.getenv('CLIP_MEDIA_PRIORITY_BATCH'):
            from .processing import editor_actor
            from ai_video_editing.runtime import owner
            with coord.store.db() as db:
                row = db.execute("SELECT actor FROM batches WHERE id=?",
                    (os.environ['CLIP_MEDIA_PRIORITY_BATCH'],)).fetchone()
                keys = [json.loads(r[0])['key'] for r in db.execute(
                    "SELECT target FROM targets WHERE batch=? AND done=0 AND stage!='排队中'"
                    " AND (progress>0 OR stage!='等待剧集导入队列') LIMIT 800",
                    (os.environ['CLIP_MEDIA_PRIORITY_BATCH'],))]
            if row:
                preferred = owner(editor_actor(json.loads(row[0])))
        return claim(rt, coord.store.sources.cat, node, preferred, keys)
    with rt.db() as db:
        job = db.execute("""SELECT * FROM catalog_imports WHERE id=? AND lease=?
            AND status='downloading' AND owner LIKE ?""", (body.get('id'),body.get('lease'),PREFIX)).fetchone()
    check(job and re.fullmatch(node+'_[a-f0-9]{32}', job['lease']), 'lost', '任务已转交', 409)
    if action == 'beat':
        size, count = body['total'], body['count']
        check(0 <= count <= (size or MAX_BYTES) <= MAX_BYTES, 'progress', '进度无效')
        catalog_imports.progress(rt, job, count, size, job['title'])
        return dict(ok=True)
    if action == 'sign':
        return object_info(rt.cloud, job, body, sign=True)
    cache = rt.root / 'batch-frames' / (job['lease']+'.part')
    if action == 'frames':
        chunk, offset = body['chunk'].encode('ascii'), body['offset']
        check(0 <= offset <= 12*1024**2 and len(chunk) <= 1024**2, 'frames', '抽帧数据过大')
        cache.parent.mkdir(mode=0o700, exist_ok=True)
        with cache.open('ab') as f:
            check(f.tell() == offset, 'part', '抽帧顺序有误', 409)
            f.write(chunk)
        return dict(ok=True)
    if action == 'finish':
        return finish(rt, job, body, cache)
    if action == 'release':
        release(rt, job)
        cache.unlink(missing_ok=True)
        return dict(ok=True)
    check(False,'action','未知操作')
