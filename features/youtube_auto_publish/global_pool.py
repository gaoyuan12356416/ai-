"""Tenant-wide supply, one destination per material. Shares the channel queue's slot and task identity."""
from datetime import datetime, timedelta
import json
import logging
import secrets

from .channel_pool import BJ, HHMM, classify, fingerprint, iso, utc, release_claims
from .channel_languages import LANGUAGE_NAMES
from .channel_removal import removal_states
from .pool_history import content
from .pool_titles import PoolTitles
from .pool_profiles import language, profile_meta, SCHEMA as PROFILE_SCHEMA
from .templates import WorkflowError, global_title_template

SCHEMA = """
CREATE TABLE IF NOT EXISTS youtube_global_pool(
 tenant TEXT PRIMARY KEY, enabled INTEGER NOT NULL DEFAULT 0, version INTEGER NOT NULL DEFAULT 0,
 mode TEXT NOT NULL DEFAULT 'fixed', times TEXT NOT NULL DEFAULT '[]', daily_count INTEGER NOT NULL DEFAULT 1,
 channels TEXT NOT NULL DEFAULT '[]', updated_by TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS youtube_global_plan(
 tenant TEXT NOT NULL,channel_id TEXT NOT NULL,day TEXT NOT NULL,times TEXT NOT NULL,
 PRIMARY KEY(tenant,channel_id,day));
CREATE INDEX IF NOT EXISTS yt_global_items ON youtube_channel_pool_item(tenant,global_pool,state,position);
"""
TABS = ('pending','unmatched','assigned','review','scheduled','published','failed','removed')


def empty_counts():
    return dict.fromkeys((*TABS, 'resolved', 'all'), 0)


def published_in_window(value, start, now):
    # Only confirmed, timezone-aware public receipts can be placed on a date.
    if not isinstance(value, str) or not value:
        return False
    try:
        stamp = datetime.fromisoformat(value.replace('Z', '+00:00'))
        return stamp.tzinfo is not None and start <= stamp <= now
    except ValueError:
        return False


def settings(c,tenant):
    row = c.execute("SELECT * FROM youtube_global_pool WHERE tenant=?",(tenant,)).fetchone()
    if not row:
        return dict(enabled=False,version=0,mode='fixed',times=[],daily_count=1,channels=[])
    return dict(enabled=bool(row['enabled']),version=row['version'],mode=row['mode'],
                times=json.loads(row['times']),daily_count=row['daily_count'],channels=json.loads(row['channels']))


def random_times(count):
    # Compress gaps before sampling. Even the 24-slot case needs no retries.
    values = sorted(secrets.SystemRandom().sample(range(1440-59*(count-1)),count))
    return ['%02d:%02d' % divmod(value+59*i,60) for i,value in enumerate(values)]


def days(now):
    today = now.astimezone(BJ).date()
    return [today.isoformat(),(today+timedelta(days=1)).isoformat()]


def ensure_plans(c,tenant,config,now):
    if config['mode'] != 'random':
        return
    for day in days(now):
        known = {r[0] for r in c.execute("SELECT channel_id FROM youtube_global_plan WHERE tenant=? AND day=?",
                                        (tenant,day))}
        c.executemany("INSERT OR IGNORE INTO youtube_global_plan VALUES(?,?,?,?)",
                      [(tenant,ch,day,json.dumps(random_times(config['daily_count'])))
                       for ch in config['channels'] if ch not in known])


def calendar(c,tenant,config,now):
    dates = days(now)
    saved = {(ch,day):json.loads(times) for ch,day,times in c.execute(
        "SELECT channel_id,day,times FROM youtube_global_plan WHERE tenant=? AND day IN (?,?)",(tenant,*dates))}
    return {ch:{d:(config['times'] if config['mode']=='fixed' else saved.get((ch,d),[]))
                for d in dates} for ch in config['channels']}


def upcoming_slots(plan,now):
    for day,times in sorted(plan.items()):
        for value in times:
            at = datetime.fromisoformat(day+'T'+value).replace(tzinfo=BJ)
            if now < at <= now+timedelta(days=1):
                yield iso(at)


def stage(row):
    if row['state']=='removed':
        return 'removed','已移除'
    if row['state']=='pending':
        if row['reason']:
            return 'unmatched','暂未匹配'
        return 'pending','待分配'
    group,label = classify(row)
    if group=='processing':
        group = {'待审核封面':'review','已预约':'scheduled'}.get(label,'assigned')
    return group,label


def requeueable(c, item_id):
    """An unbound failure only. Never revive superseded rows, leases or task receipts."""
    return c.execute("""SELECT 1 FROM youtube_channel_pool_item i
        WHERE i.id=? AND i.global_pool=1 AND i.state='failed' AND i.preparation_id IS NULL
          AND i.slot IS NULL AND i.claim IS NULL AND i.lease_until=0 AND i.request IS NULL
          AND NOT EXISTS (SELECT 1 FROM youtube_channel_pool_slot s WHERE s.item_id=i.id)
          AND NOT EXISTS (SELECT 1 FROM youtube_channel_pool_item other
              WHERE other.tenant=i.tenant AND other.global_pool=1 AND other.material_id=i.material_id
              AND (other.id>i.id OR other.state IN ('pending','creating','bound')))""",
        (item_id,)).fetchone() is not None


class GlobalPool:
    def __init__(self,workflow):
        self.w = workflow
        self.titles = PoolTitles(workflow.source)
        with workflow.db() as c:
            c.executescript(SCHEMA + PROFILE_SCHEMA)

    def listing(self,actor,tab,page,*,language_filter=None,published_period='all'):
        if tab not in (*TABS,'all') or not 1 <= page <= 100000 or published_period not in ('all','7d'):
            raise WorkflowError('invalid_filter','请选择有效的状态、页码和发布范围')
        tenant,owner = self.w._actor(actor)
        # No filter includes every language. An explicit empty code selects unlabelled items.
        selected = language(language_filter) if language_filter is not None else None
        start = (page-1)*50
        items,counts,filtered_count = [],empty_counts(),0
        with self.w.db() as c:
            c.execute('BEGIN')
            config = settings(c,tenant)
            now = utc()
            since = now.astimezone(BJ).replace(hour=0,minute=0,second=0,microsecond=0)-timedelta(days=6)
            plans = calendar(c,tenant,config,now)
            meta = profile_meta(c)
            # Keep zero-stock languages visible for the saved channel selection.
            channels = set(config['channels'])
            by_language = {language(code): empty_counts() for ch,code in c.execute(
                "SELECT channel_id,language FROM youtube_channel_template WHERE tenant=?", (tenant,))
                if ch in channels and language(code)}
            # Resolve earlier failures against a later public receipt in this tenant's
            # global pool. The window covers the whole queue regardless of tab or page.
            query = """SELECT i.id,i.material_id,i.app_id,i.content_id,i.name,i.language,i.state,i.reason,i.assignment,
                i.pin_order,
                i.channel_name,i.channel_id,i.owner,i.owner_name,i.slot,i.preparation_id,i.created_at,
                p.state phase,json_extract(p.body,'$.error.message') prep_error,
                coalesce(nullif(l.publish_at,''),json_extract(p.body,'$.publish_at'),i.slot) publish_at,
                l.status,l.video_state,l.comment_status,l.public_status,l.video_id,l.video_published_at_utc,
                l.unknown_outcome,l.schedule_status,l.error_message,
                MAX(CASE WHEN i.state='bound' AND p.tenant=i.tenant
                              AND l.source_material_id=i.material_id AND l.channel_id=i.channel_id
                              AND l.unknown_outcome=0 AND l.status<>'unknown'
                              AND (l.public_status='succeeded' OR l.video_state='published')
                         THEN i.id ELSE 0 END) OVER (PARTITION BY i.material_id) AS published_item_id
                FROM youtube_channel_pool_item i
                LEFT JOIN youtube_auto_preparation p ON p.id=i.preparation_id
                LEFT JOIN drama_youtube_publish l ON l.preparation_id=p.id AND l.workflow='reviewed_thumbnail'
                WHERE i.tenant=? AND i.global_pool=1 ORDER BY """
            if tab in ('pending','unmatched'):
                query += "i.pin_order DESC,i.position,i.id"
            elif tab=='all':
                query += "CASE WHEN i.state='pending' THEN i.pin_order ELSE 0 END DESC,i.id DESC"
            else:
                query += 'i.id DESC'
            for row in c.execute(query,(tenant,)):
                group,label = stage(row)
                if (row['state']=='failed' and row['preparation_id'] is None
                        and row['id'] < row['published_item_id']):
                    group,label = 'resolved','已解决 · 重新入池后已公开'
                code = language(row['language'])
                if code not in by_language:
                    by_language[code] = empty_counts()
                bucket = by_language[code]
                # The date range belongs only to the published tab, never to all history.
                counts['all'] += 1
                bucket['all'] += 1
                in_period = (group != 'published' or published_period == 'all' or
                             published_in_window(row['video_published_at_utc'], since, now))
                if in_period:
                    counts[group] += 1
                    bucket[group] += 1
                if tab != 'all' and (tab != group or not in_period):
                    continue
                if selected is not None and selected != code:
                    continue
                filtered_count += 1
                if not start < filtered_count <= start+50:
                    continue
                item = {k:row[k] for k in ('id','material_id','app_id','content_id','name','language','reason','assignment',
                        'channel_name','channel_id','owner_name','publish_at','created_at')}
                item.update(group=group,label=label,queued=row['state']=='pending',
                            pinned=row['state']=='pending' and bool(row['pin_order']))
                if group=='resolved':
                    item['reason'] = ''
                if owner==row['owner'] or actor.get('role')=='admin':
                    item['task_id'] = row['preparation_id']
                    if group=='failed':
                        item['reason'] = item['reason'] or row['error_message'] or row['prep_error'] or ''
                        item['can_requeue'] = row['state']=='failed' and requeueable(c, row['id'])
                if group=='published':
                    item.update(video_id=row['video_id'],published_at=row['video_published_at_utc'])
                items.append(item)
        self.titles.enrich(items)
        languages = [dict(language=code, language_label=LANGUAGE_NAMES.get(code, code) or '未设语种',
                          counts=values) for code,values in by_language.items()]
        languages.sort(key=lambda r: (r['counts']['pending'], r['language']))
        return dict(pool=config,plans=plans,counts=counts,items=items,page=page,profile_meta=meta,
                    language_counts=languages,filtered_count=filtered_count)

    def requeue(self, actor, item_id):
        """Recheck the original material outside the write lock and return it to the tail."""
        if type(item_id) is not int or not 0 < item_id < 2**63:
            raise WorkflowError('invalid_item', '请选择一条准备失败的素材')

        def load(c):
            row = c.execute("SELECT * FROM youtube_channel_pool_item WHERE id=? AND global_pool=1",
                            (item_id,)).fetchone()
            self.w._allowed(actor, row)
            if not requeueable(c, item_id):
                raise WorkflowError('retry_changed', '该素材已重新入池、已有任务或状态已变化，请刷新队列', 409)
            return row

        with self.w.db() as c:
            original = load(c)
        material = self.w.source.get(original['material_id'])
        with self.w.db(True) as c:
            row = load(c)
            if not content(row['content_id']) or fingerprint(material) != row['fingerprint']:
                raise WorkflowError('material_changed', '素材文件或归属已改变，请通过「批量添加 ID」重新核对素材', 409)
            # The next assignment may pick another channel. Preparation always
            # repeats validation using that channel's frozen template and live history.
            template = c.execute("SELECT title_template FROM youtube_channel_template WHERE tenant=? AND channel_id=?",
                                 (row['tenant'],row['channel_id'])).fetchone()
            global_title_template((template and template[0]) or '{name}', material)
            c.execute("""UPDATE youtube_channel_pool_item SET state='pending',channel_id='',channel_name='',
                         reason='',assignment='',pin_order=0,name=?,position=(
                            SELECT coalesce(max(position),0)+1 FROM youtube_channel_pool_item
                            WHERE tenant=? AND global_pool=1 AND state='pending')
                         WHERE id=?""", (material['name'],row['tenant'],item_id))
        logging.info('YouTube global requeue item=%s material=%s actor=%s previous=%s',
                     item_id, row['material_id'], actor['user_id'], row['reason'][:240])
        return dict(ok=True,accepted=1,item_id=item_id,material_id=row['material_id'])

    def change(self,actor,action,data):
        tenant,owner = self.w._actor(actor)
        key = (tenant,'')
        w = self.w
        if action=='items/preview':
            return w.pools.preview(actor,key,data)
        # Use the same /items route as ordinary admission, including both the
        # channel list and publishing permissions checked by the main dispatcher.
        if action=='items' and 'retry_item_id' in data:
            return self.requeue(actor, data['retry_item_id'])
        if action=='settings':
            channels = data.get('channels')
            if not isinstance(channels,list) or not all(isinstance(x,str) and x for x in channels):
                raise WorkflowError('invalid_channel','请从频道列表选择频道')
            channels = list(dict.fromkeys(channels))
            mode = data.get('mode')
            times = data.get('times',[]) if mode=='fixed' else []
            count = data.get('daily_count',1) if mode=='random' else 1
            if mode not in ('fixed','random') or type(count)!=int or not 1<=count<=24:
                raise WorkflowError('invalid_schedule','随机发布请设置每天 1 至 24 条')
            if mode=='fixed' and (not isinstance(times,list) or not times or
                    not all(isinstance(t,str) and HHMM.fullmatch(t) for t in times) or len(set(times))!=len(times)):
                raise WorkflowError('invalid_schedule','请按 HH:mm 填写不重复的北京时间')
            if channels:
                available = w.channel_directory.options(actor)['channels'] if w.channel_directory else w.channels(actor)
                if not set(channels).issubset({row['channel_id'] for row in available}):
                    raise WorkflowError('identity_changed','频道列表有更新，请刷新后重新选择',409)
        now = utc()
        with w.db(True) as c:
            c.execute("INSERT OR IGNORE INTO youtube_global_pool(tenant) VALUES(?)",(tenant,))
            cfg = settings(c,tenant)
            if action=='items':
                n = w.pools.admit(c,actor,key,data)
                if n is False:
                    return dict(ok=True,replayed=True,accepted=0)
                return dict(ok=True,accepted=n)
            if type(data.get('expected_version'))!=int or data['expected_version']!=cfg['version']:
                raise WorkflowError('pool_conflict','全局池已更新，请刷新后再操作',409)
            if action in ('move','remove'):
                w.pools.reorder(c,key,action,data)
            elif action=='settings':
                if cfg['enabled'] and not channels:
                    raise WorkflowError('missing_channels','请至少选择一个频道，或先暂停计划')
                states = removal_states(c, tenant)
                if any(ch in states and states[ch].removed for ch in channels):
                    raise WorkflowError('identity_changed','有频道已删除，请刷新后重新选择',409)
                release_claims(c, tenant, shared=True)
                if mode=='random' and count!=cfg['daily_count']:
                    # Do not redraw today or any day with an already assigned video.
                    tomorrow = days(now)[1]
                    c.execute("""DELETE FROM youtube_global_plan WHERE tenant=? AND day=? AND NOT EXISTS
                        (SELECT 1 FROM youtube_channel_pool_item i WHERE i.tenant=youtube_global_plan.tenant
                         AND i.channel_id=youtube_global_plan.channel_id AND i.global_pool=1
                         AND date(i.slot,'+8 hours')=youtube_global_plan.day)""",(tenant,tomorrow))
                c.execute("UPDATE youtube_global_pool SET channels=?,mode=?,times=?,daily_count=? WHERE tenant=?",
                          (json.dumps(channels),mode,json.dumps(sorted(times)),count,tenant))
                c.execute("""UPDATE youtube_channel_pool_item SET reason='' WHERE tenant=? AND global_pool=1
                              AND state='pending' AND reason<>''""",(tenant,))
            elif action=='enable':
                if not w.enabled:
                    raise WorkflowError('feature_disabled','YouTube 自动发布未启用',409)
                if not cfg['channels'] or (cfg['mode']=='fixed' and not cfg['times']):
                    raise WorkflowError('missing_settings','请先选择频道、设置排期并保存')
                c.execute("UPDATE youtube_global_pool SET enabled=1 WHERE tenant=?",(tenant,))
            elif action=='pause':
                release_claims(c, tenant, shared=True)
                c.execute("UPDATE youtube_global_pool SET enabled=0 WHERE tenant=?",(tenant,))
            else:
                raise WorkflowError('invalid_action','操作不存在',404)
            c.execute("UPDATE youtube_global_pool SET version=version+1,updated_by=? WHERE tenant=?",(owner,tenant))
            ensure_plans(c,tenant,settings(c,tenant),now)
        return dict(ok=True)
