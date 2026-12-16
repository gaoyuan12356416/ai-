"""Durable Shorts plans. The normal YouTube ledger owns all platform writes."""
from contextlib import closing
from datetime import timedelta
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3

from .channel_pool import iso, utc, BJ, HHMM, MID
from .templates import WorkflowError

SCHEMA = """
CREATE TABLE IF NOT EXISTS youtube_shorts_prior(
 material_id TEXT PRIMARY KEY,channel_id TEXT NOT NULL,content_id TEXT NOT NULL,published_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS youtube_shorts_template(
 id INTEGER PRIMARY KEY,tenant TEXT NOT NULL,owner TEXT NOT NULL,name TEXT NOT NULL,
 version INTEGER NOT NULL,enabled INTEGER NOT NULL DEFAULT 0,config TEXT NOT NULL,
 updated_at TEXT NOT NULL,notice TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS youtube_shorts_run(
 id INTEGER PRIMARY KEY,tenant TEXT NOT NULL,owner TEXT NOT NULL,template_id INTEGER NOT NULL,
 template_name TEXT NOT NULL,version INTEGER NOT NULL,config TEXT NOT NULL,mode TEXT NOT NULL,
 created_at TEXT NOT NULL,operation_id TEXT NOT NULL,digest TEXT NOT NULL,skipped TEXT NOT NULL,
 UNIQUE(tenant,owner,operation_id));
CREATE TABLE IF NOT EXISTS youtube_shorts_inventory(
 template_id INTEGER NOT NULL,material_id TEXT NOT NULL,PRIMARY KEY(template_id,material_id));
CREATE TABLE IF NOT EXISTS youtube_shorts_job(
 task_id TEXT PRIMARY KEY,material_id TEXT NOT NULL,content_id TEXT NOT NULL,channel_id TEXT NOT NULL,
 channel_name TEXT NOT NULL,local_id TEXT NOT NULL,language TEXT NOT NULL,run_id INTEGER NOT NULL,
 candidate TEXT NOT NULL,scheduled_at TEXT NOT NULL,created_at TEXT NOT NULL,
 state TEXT NOT NULL,reason TEXT NOT NULL DEFAULT '',lease_until REAL DEFAULT 0,
 copy TEXT NOT NULL DEFAULT '',series INTEGER,episode INTEGER);
CREATE UNIQUE INDEX IF NOT EXISTS yt_shorts_mid ON youtube_shorts_job(material_id) WHERE state<>'cancelled';
CREATE INDEX IF NOT EXISTS yt_shorts_batch ON youtube_shorts_job(run_id);
CREATE INDEX IF NOT EXISTS yt_shorts_state ON youtube_shorts_job(state,lease_until);
CREATE INDEX IF NOT EXISTS yt_shorts_cooldown ON youtube_shorts_job(channel_id,content_id);
CREATE UNIQUE INDEX IF NOT EXISTS yt_shorts_time ON youtube_shorts_job(channel_id,scheduled_at)
 WHERE scheduled_at<>'';
CREATE TABLE IF NOT EXISTS youtube_shorts_code(
 code TEXT PRIMARY KEY, task_id TEXT NOT NULL UNIQUE,channel_id TEXT NOT NULL,content_id TEXT NOT NULL,
 material_id TEXT NOT NULL,created_at TEXT NOT NULL,long_url TEXT NOT NULL DEFAULT '',
 ledger_id INTEGER UNIQUE,template_id TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS youtube_shorts_slot(
 template_id INTEGER NOT NULL,local_id TEXT NOT NULL,at_utc TEXT NOT NULL,run_id INTEGER,
 PRIMARY KEY(template_id,local_id,at_utc));
CREATE TABLE IF NOT EXISTS youtube_shorts_series(
 id INTEGER PRIMARY KEY,tenant TEXT NOT NULL,template_id INTEGER NOT NULL,channel_id TEXT NOT NULL,
 content_id TEXT NOT NULL,active INTEGER NOT NULL DEFAULT 1);
CREATE UNIQUE INDEX IF NOT EXISTS yt_series_active ON youtube_shorts_series(tenant,content_id) WHERE active=1;
"""


def dump(data):
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def sha(data):
    return hashlib.sha256(dump(data).encode()).hexdigest()


def check(ok, message, code='invalid_request', status=400):
    if not ok:
        raise WorkflowError(code, message, status)


def ids(values, limit=1000, pattern=MID):
    check(isinstance(values, list) and 0 < len(values) <= limit, '请核对编号数量')
    result = [str(v).strip() for v in values]
    check(len(set(result)) == len(result) and all(pattern.fullmatch(v) for v in result), '编号格式错误或存在重复')
    return result


def config_for(data):
    from .shorts_source import validate_config
    check(isinstance(data, dict), '模板设置不完整')
    cfg = validate_config(dict(data))
    cfg['channel_ids'] = ids(cfg.get('channel_ids'))
    s = cfg.get('schedule')
    check(isinstance(s, dict) and s.get('mode') in ('fixed','random'), '请选择排期方式')
    if s['mode'] == 'fixed':
        s['times'] = sorted(ids(s.get('times'), 24, HHMM))
    else:
        count = s.get('daily_count')
        check(type(count) is int and 1 <= count <= 24, '每天发布 1 至 24 条')
    days = cfg.setdefault('cooldown_days', 7)
    check(type(days) is int and 0 <= days <= 3650, '同剧冷却天数无效')
    check(cfg.setdefault('cover_mode', 'auto') in ('auto','review'), '封面模式无效')
    check(cfg.setdefault('ai_copy', 'no') in ('no','general'), '文案来源无效')
    for key, default in [('title_template','{name}'), ('caption_template','{desc} #Shorts')]:
        value = cfg.setdefault(key,default)
        check(isinstance(value,str) and value.strip() and len(value.encode()) <= 5000, '请填写有效的标题和说明')
        check(not re.search(r'[{}<>]',re.sub(r'\{(?:code|name|desc|url)\}','',value)), '仅支持 {code}、{name}、{desc} 和 {url}')
    return cfg


def reserve_time(c,tenant,channel,slot):
    c.execute("INSERT INTO youtube_channel_pool_slot(tenant,channel_id,at_utc,reason) VALUES(?,?,?,'YouTube Shorts')",
              (tenant,channel,slot))


def end_series(c,series):
    if series:
        c.execute("UPDATE youtube_shorts_series SET active=0 WHERE id=?",(series,))
        c.execute("""UPDATE youtube_shorts_job SET state='cancelled',reason='连载已结束，后续素材已释放'
                    WHERE series=? AND state='waiting'""",(series,))


def move_slot(c,task,at,*,cancel=False,hold=False,confirmed=''):
    """Inside the same writer transaction as a schedule change. Keep both slots until readback."""
    job = c.execute("""SELECT j.*,r.tenant FROM youtube_shorts_job j JOIN youtube_shorts_run r ON r.id=j.run_id
                    WHERE j.task_id=?""",(task,)).fetchone()
    check(job,'未找到对应的 Shorts 排期','not_found',404)
    channel,tenant,old = job['channel_id'],job['tenant'],job['scheduled_at']
    start = json.loads(job['candidate']).get('not_before') or ''
    if not cancel:
        check(not start or (at or iso(utc()))>=start,'不能早于该剧上线时间公开','too_early',409)
    if at and at!=old and at!=confirmed:
        try:
            reserve_time(c,tenant,channel,at)
        except sqlite3.IntegrityError:
            raise WorkflowError('slot_busy','频道此时段已有任务',409) from None
    if not hold:
        for prev in {old,confirmed}-{at,''}:
            c.execute("""DELETE FROM youtube_channel_pool_slot
                    WHERE tenant=? AND channel_id=? AND at_utc=? AND reason='YouTube Shorts' AND item_id IS NULL""",
                      (tenant,channel,prev))
        if cancel:
            end_series(c,job['series'])
    c.execute('UPDATE youtube_shorts_job SET scheduled_at=? WHERE task_id=?',(at,task))


def allocate(c, job, template):
    for _ in range(100):
        code = ''.join(secrets.choice('ABCDEFGHJKLMNPQRSTUVWXYZ23456789') for _ in range(4))
        if c.execute("""INSERT INTO youtube_shorts_code(code,task_id,channel_id,content_id,material_id,created_at,template_id)
                         VALUES(?,?,?,?,?,?,?) ON CONFLICT(code) DO NOTHING""",
                     (code,job['task_id'],job['channel_id'],job['content_id'],job['material_id'],job['created_at'],template)).rowcount:
            return code
    raise WorkflowError('no_code','暂时无法分配剧码',503)


def bind(c, body, ledger, target):
    code = body['shorts']['code']
    check(target and ledger['title'].startswith('【'+code+'】') and
          ledger['description_rendered'].splitlines()[0] == '🔍 【'+code+'】', '发布文案与追剧码不一致','code_conflict',409)
    ok = c.execute("""UPDATE youtube_shorts_code SET long_url=?,ledger_id=?
         WHERE task_id=? AND code=? AND channel_id=? AND material_id=? AND content_id=?
         AND (ledger_id IS NULL OR (ledger_id=? AND long_url=?))""",
         (target,ledger['id'],body['id'],code,ledger['channel_id'],ledger['source_material_id'],
          ledger['content_id'],ledger['id'],target)).rowcount
    check(ok == 1,'剧码归因与发布记录不一致','code_conflict',409)


def present(row):
    result = dict(row)
    result['config'] = json.loads(result['config'])
    result['enabled'] = bool(result['enabled'])
    return result


def template(w, c, actor, tid, version=None):
    row = c.execute('SELECT * FROM youtube_shorts_template WHERE id=?',(tid,)).fetchone()
    w._allowed(actor,row)
    if version is not None:
        check(version == row['version'], '模板已变更，请刷新后重试','version_changed',409)
    return present(row)


def scope(w,actor):
    tenant,owner = w._actor(actor)
    return (tenant,'' if actor.get('role') == 'admin' else owner)


WITH_INVENTORY = """SELECT t.*,
            count(i.material_id) inventory_total,
            count(CASE WHEN p.material_id IS NULL AND j.task_id IS NULL THEN i.material_id END) inventory_available
            FROM youtube_shorts_template t
            LEFT JOIN youtube_shorts_inventory i ON i.template_id=t.id
            LEFT JOIN youtube_shorts_prior p ON p.material_id=i.material_id
            LEFT JOIN youtube_shorts_job j ON j.material_id=i.material_id AND j.state<>'cancelled'
            """


def _summaries(c,rows,tenant):
    """Project the same Beijing slots as the worker, without making reservations."""
    from .shorts_worker import upcoming
    now = utc()
    names = {}
    if rows and c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='drama_admin_user'").fetchone():
        names = dict(c.execute("""SELECT u.user_id,u.name FROM drama_admin_user u
          WHERE u.tenant_key=? AND u.user_id IN (SELECT owner FROM youtube_shorts_template WHERE tenant=?)""",
          (tenant,tenant)))
    items = []
    for row in rows:
        item = present(row)
        item['owner_name'] = names.get(item['owner']) or ''
        item['next_plan_at'] = ''
        if item['enabled']:
            cfg = item['config']
            keys = cfg['channel_ids'] if cfg['schedule']['mode']=='random' else cfg['channel_ids'][:1]
            item['next_plan_at'] = min((next(upcoming(item,k,now),'') for k in keys),default='')
        items.append(item)
    return items


def listing(w,actor):
    tenant,owner = scope(w,actor)
    with w.db() as c:
        rows = c.execute(WITH_INVENTORY+"""
            WHERE t.tenant=? AND (?='' OR t.owner=?) GROUP BY t.id ORDER BY t.id DESC""",(tenant,owner,owner)).fetchall()
        today = utc().astimezone(BJ).date().isoformat()
        published = c.execute("""SELECT COUNT(DISTINCT l.video_id) FROM youtube_shorts_run r
            JOIN youtube_shorts_job j ON j.run_id=r.id
            JOIN drama_youtube_publish l ON l.preparation_id=j.task_id AND l.workflow='reviewed_thumbnail'
            WHERE r.tenant=? AND (?='' OR r.owner=?) AND l.video_state='published'
            AND l.public_status='succeeded' AND l.video_id<>'' AND date(l.video_published_at_utc,'+8 hours')=?""",
            (tenant,owner,owner,today)).fetchone()[0]
        return dict(items=_summaries(c,rows,tenant),published_today=published)


def _change_inventory(c, tid, data):
    action = data.get('action','add')
    check(action in ('add','remove'),'素材池操作无效')
    values = data.get('material_ids')
    check(isinstance(values,list) and 0 < len(values) <= 1000,'每次可添加或移除 1 至 1000 个素材 ID')
    mids = ids(list(dict.fromkeys(str(v).strip() for v in values)))
    if action == 'add':
        result = c.executemany('INSERT OR IGNORE INTO youtube_shorts_inventory VALUES(?,?)',
                               [(tid,mid) for mid in mids])
    else:
        # Removing a pool membership never cancels a task or releases a reservation.
        result = c.executemany("""DELETE FROM youtube_shorts_inventory WHERE template_id=? AND material_id=?
            AND NOT EXISTS(SELECT 1 FROM youtube_shorts_prior WHERE material_id=?)
            AND NOT EXISTS(SELECT 1 FROM youtube_shorts_job WHERE material_id=? AND state<>'cancelled')""",
            [(tid,mid,mid,mid) for mid in mids])
    return dict(added=result.rowcount if action=='add' else 0,
                removed=result.rowcount if action=='remove' else 0)


def save(w,actor,tid,action,data):
    tenant,owner = w._actor(actor)
    if not action:
        name = data.get('name')
        check(isinstance(name,str) and 0 < len(name.strip()) <= 120, '请填写模板名称')
        cfg = config_for(data.get('config'))
        if w.channel_directory:
            actual = w.channel_directory.identities(set(cfg['channel_ids']))
            check(all(k in actual for k in cfg['channel_ids']), '所选频道不存在，请刷新列表')
            cfg['channel_map'] = {k:actual[k] for k in cfg['channel_ids']}
        else:
            cfg['channel_map'] = {str(v['id']):v['channel_id'] for v in w.channels(actor)}
    with w.db(True) as c:
        if tid:
            template(w,c,actor,tid,data.get('version',-1))
            if not action:
                active = {ch for ch, in c.execute('SELECT channel_id FROM youtube_shorts_series WHERE template_id=? AND active=1',(tid,))}
                check(active <= set(cfg['channel_map'].values()),'连载尚未结束，请保留原发布频道')
            if action:
                c.execute("""UPDATE youtube_shorts_template SET enabled=?,version=version+1,updated_at=?,notice=''
                    WHERE id=?""",(int(action=='enable'),iso(utc()),tid))
            else:
                c.execute("""UPDATE youtube_shorts_template SET name=?,config=?,version=version+1,updated_at=?,notice=''
                    WHERE id=?""",(name.strip(),dump(cfg),iso(utc()),tid))
        else:
            tid = c.execute("""INSERT INTO youtube_shorts_template(tenant,owner,name,config,version,updated_at)
                               VALUES(?,?,?,?,1,?)""",(tenant,owner,name.strip(),dump(cfg),iso(utc()))).lastrowid
        changes = {}
        if not action and 'material_ids' in data and data['material_ids'] != []:
            changes = _change_inventory(c,tid,dict(material_ids=data['material_ids']))
        if not action and cfg['model']=='pool':
            outside = c.execute("""SELECT 1 FROM youtube_shorts_series s
                JOIN youtube_shorts_job j ON j.series=s.id
                LEFT JOIN youtube_shorts_inventory i ON i.template_id=s.template_id AND i.material_id=j.material_id
                WHERE s.template_id=? AND s.active=1 AND j.state='waiting' AND i.material_id IS NULL LIMIT 1""",
                (tid,)).fetchone()
            check(not outside,'请先将待续发的连载素材加入本模板素材池，再切换选材方式')
        saved = c.execute(WITH_INVENTORY+' WHERE t.id=? AND t.tenant=? GROUP BY t.id',(tid,tenant)).fetchone()
        return {'template':_summaries(c,[saved],tenant)[0], **changes}


JOIN = """ FROM youtube_shorts_job j
 LEFT JOIN youtube_auto_preparation p ON p.id=j.task_id
 LEFT JOIN drama_youtube_publish l ON l.preparation_id=j.task_id AND l.workflow='reviewed_thumbnail'
 LEFT JOIN youtube_shorts_code k ON k.task_id=j.task_id """
STATUS = """CASE WHEN l.video_state='published' AND l.public_status='succeeded' THEN 'published'
 WHEN l.unknown_outcome OR l.status='unknown' THEN 'unknown'
 WHEN l.status='cancelled' OR p.state='cancelled' THEN 'cancelled'
 WHEN l.status IN ('failed','schedule_missed') OR p.state IN ('generation_failed','enqueue_failed','schedule_missed') THEN 'failed'
 WHEN l.status IN ('scheduled','schedule_pending') THEN 'scheduled'
 WHEN l.id IS NOT NULL THEN 'queued' WHEN p.state='review' THEN 'review'
 WHEN p.id IS NOT NULL THEN 'preparing' WHEN j.state='waiting' THEN 'reserved' ELSE j.state END"""

# A rejection before reserve() commits leaves the business record queued.
# Limit the lookup to never-started, actor-visible Shorts in this response.
UNCLAIMED = """CASE WHEN l.production_template='shorts_180_v1' AND l.status='queued'
 AND l.video_state='queued' AND l.pipeline_dispatch_key='' AND l.lease_owner=''
 AND l.video_id='' AND l.video_attempt_count=0 AND l.resumable_session_uri=''
 AND NOT l.unknown_outcome THEN 'youtube:publish:'||l.id END AS _dispatch_key"""


def _show_rejections(items):
    candidates = {}
    for item in items:
        key = item.pop('_dispatch_key')
        if key and item['status']=='queued':
            candidates[key] = item
    if not candidates or os.getenv('PIPELINE_YOUTUBE_DISPATCH_ENABLED')!='1':
        return
    path = Path(os.getenv('PIPELINE_DISPATCH_DB_PATH','/mnt/data-disk/pipeline-dispatch/dispatch.sqlite3'))
    try:
        with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True,timeout=0.2)) as dispatch:
            dispatch.execute('PRAGMA query_only=ON')
            keys = list(candidates)
            for i in range(0,len(keys),400):
                part = keys[i:i+400]
                placeholders = ','.join('?' for _ in part)
                rows = dispatch.execute(f"""SELECT source_key,error_code FROM pipeline_job
                    WHERE source_key IN ({placeholders}) AND stage='publish' AND channel='youtube'
                    AND family='publish' AND status='failed' AND external_intent=0
                    AND COALESCE(length(canonical_receipt),0)=0""", part)
                for key, code in rows:
                    item = candidates[key]
                    item['status'] = 'failed'
                    if 'message' in item:
                        item['message'] = {
                            'youtube_approved_cover_invalid':'封面校验未通过，视频未上传。',
                            'youtube_shorts_code_mismatch':'追剧码与发布文案不匹配，视频未上传。',
                        }.get(code,'发布前检查失败，视频未上传。请核对原任务。')
    except (OSError,sqlite3.Error):
        # The dispatcher is optional. Never infer a failure from a missing read.
        return


def inventory(w,actor,tid,data=None):
    with w.db(data is not None) as c:
        template(w,c,actor,tid)
        changes = _change_inventory(c,tid,data) if data is not None else dict(added=0,removed=0)
        rows = c.execute("""SELECT i.material_id,CASE WHEN i.material_id IN (SELECT material_id FROM youtube_shorts_prior) THEN 'published'
            WHEN j.task_id IS NULL THEN 'available'
            ELSE """+STATUS+""" END status,COALESCE(j.channel_name,'') channel_name,"""+UNCLAIMED+"""
            FROM youtube_shorts_inventory i LEFT JOIN youtube_shorts_job j ON i.material_id=j.material_id AND j.state<>'cancelled'
            LEFT JOIN youtube_auto_preparation p ON p.id=j.task_id
            LEFT JOIN drama_youtube_publish l ON l.preparation_id=j.task_id AND l.workflow='reviewed_thumbnail'
            WHERE i.template_id=? ORDER BY i.rowid""",(tid,))
        items = [dict(r) for r in rows]
    _show_rejections(items)
    return {'items':items, **changes}


def runs(w,actor,rid=None):
    tenant,owner = scope(w,actor)
    with w.db() as c:
        rows = c.execute("""SELECT id,template_id,template_name,version,mode,created_at,skipped FROM youtube_shorts_run
            WHERE tenant=? AND (?='' OR owner=?) AND (? IS NULL OR id=?) ORDER BY id DESC LIMIT 100""",
            (tenant,owner,owner,rid,rid)).fetchall()
        groups = []
        for row in rows:
            v = dict(row)
            skipped = json.loads(v.pop('skipped'))
            fields = """j.channel_id,j.channel_name,j.content_id,j.material_id,j.language,j.scheduled_at,
                j.task_id,j.candidate,j.reason,j.copy,k.code,l.video_id,l.error_code,j.episode,
                p.id IS NOT NULL AS has_task, (j.state='failed' AND p.id IS NULL AND l.id IS NULL) AS can_retry,
                (j.state IN ('failed','waiting') AND p.id IS NULL AND l.id IS NULL) AS can_release,
                COALESCE(NULLIF(l.error_message,''),json_extract(p.body,'$.error.message')) AS message,
                json_extract(p.body,'$.title') AS title,json_extract(p.body,'$.description') AS description,""" if rid else ''
            jobs = [dict(j) for j in c.execute("SELECT "+fields+UNCLAIMED+","+STATUS+" AS status "+JOIN+" WHERE j.run_id=? ORDER BY j.rowid",(v['id'],))]
            groups.append((v,skipped,jobs))
        _show_rejections(job for _,_,jobs in groups for job in jobs)
        items = []
        for v,skipped,jobs in groups:
            if rid:
                for job in jobs:
                    meta = json.loads(job.pop('candidate'))
                    copy = json.loads(job.pop('copy') or '{}')
                    job.update({k:meta.get(k,'') for k in ('material_name','drama_name','profile_score','material_metrics','drama_metrics','source_duration_seconds','pool_trigger_at')})
                    job['reason'] = job.pop('message') or job.pop('error_code') or job['reason'] or copy.get('reason','')
                    for k in ('title','description'):
                        job[k] = job.get(k) or copy.get(k,'')
                v['rows'] = jobs+skipped
            states = [j['status'] for j in jobs]
            v.update(total=len(states)+len(skipped),skipped=len(skipped),published=states.count('published'),
                     failed=states.count('failed'),status=('skipped' if not states else
                     'unknown' if 'unknown' in states else 'failed' if 'failed' in states else
                     'published' if all(s=='published' for s in states) else
                     'cancelled' if all(s in ('published','cancelled') for s in states) else
                     'review' if 'review' in states else 'scheduled' if 'scheduled' in states else 'pending'))
            items.append(v)
        if rid:
            check(items,'执行记录不存在','not_found',404)
            return items[0]
        return {'items':items}
