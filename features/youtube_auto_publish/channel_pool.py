"""Tenant-shared YouTube channel queues. Only the existing workflow can publish."""
import hashlib
import json
import re
import time
import uuid
from datetime import datetime, timedelta, timezone

from .templates import WorkflowError
from .channel_removal import require_listed
from .pool_history import conflict, content, ensure_free, reservations

BJ = timezone(timedelta(hours=8))
HHMM = re.compile(r'(?:[01]\d|2[0-3]):[0-5]\d', re.ASCII)
MID = re.compile(r'[1-9][0-9]{0,18}')
SCHEMA = """
CREATE TABLE IF NOT EXISTS youtube_channel_pool(
 tenant TEXT NOT NULL, channel_id TEXT NOT NULL, local_id TEXT NOT NULL,
 times TEXT NOT NULL DEFAULT '[]', enabled INTEGER NOT NULL DEFAULT 0,
 version INTEGER NOT NULL DEFAULT 0, checked_at TEXT NOT NULL DEFAULT '',
 reason TEXT NOT NULL DEFAULT '', updated_by TEXT NOT NULL DEFAULT '',
 PRIMARY KEY(tenant,channel_id));
CREATE TABLE IF NOT EXISTS youtube_channel_pool_item(
 id INTEGER PRIMARY KEY, tenant TEXT NOT NULL, channel_id TEXT NOT NULL,
 material_id TEXT NOT NULL, name TEXT NOT NULL, language TEXT NOT NULL,
 fingerprint TEXT NOT NULL, confirmed_public_id INTEGER NOT NULL,
 owner TEXT NOT NULL, owner_name TEXT NOT NULL, created_at TEXT NOT NULL,
 position INTEGER NOT NULL, state TEXT NOT NULL DEFAULT 'pending',
 slot TEXT, preparation_id TEXT UNIQUE, reason TEXT NOT NULL DEFAULT '',
 claim TEXT, lease_until REAL NOT NULL DEFAULT 0, request TEXT);
CREATE INDEX IF NOT EXISTS yt_pool_queue ON youtube_channel_pool_item(tenant,channel_id,state,position);
CREATE UNIQUE INDEX IF NOT EXISTS yt_pool_active ON youtube_channel_pool_item(tenant,channel_id,material_id)
 WHERE state IN ('pending','creating');
CREATE TABLE IF NOT EXISTS youtube_channel_pool_slot(
 tenant TEXT NOT NULL, channel_id TEXT NOT NULL, at_utc TEXT NOT NULL,
 item_id INTEGER UNIQUE, reason TEXT NOT NULL DEFAULT '',
 PRIMARY KEY(tenant,channel_id,at_utc));
CREATE TABLE IF NOT EXISTS youtube_channel_pool_import(
 id TEXT PRIMARY KEY, tenant TEXT NOT NULL, channel_id TEXT NOT NULL, owner TEXT NOT NULL,
 version INTEGER NOT NULL, template_version INTEGER NOT NULL, items TEXT NOT NULL,
 expires REAL NOT NULL, accepted INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS yt_pool_pending_import ON youtube_channel_pool_import(accepted,expires);
"""


def utc():
    return datetime.now(timezone.utc)


def iso(value):
    return value.astimezone(timezone.utc).isoformat(timespec='seconds').replace('+00:00', 'Z')


def upcoming(times, start):
    """One occurrence of each local time in the next 24 hours, in UTC order."""
    local = start.astimezone(BJ)
    result = []
    for clock in times:
        hour, minute = map(int, clock.split(':'))
        at = local.replace(hour=hour, minute=minute, second=0, microsecond=0)
        result.append(iso(at if at > local else at + timedelta(days=1)))
    return sorted(result)


def fingerprint(material):
    raw = [str(material.get(k) or '') for k in ('id', 'url', 'app_id', 'content_id', 'language')]
    return hashlib.sha256(json.dumps(raw).encode()).hexdigest()


def language_warning(channel, material):
    def canonical(code):
        value = (code or '').strip().lower().replace('_', '-')
        return 'ja' if value == 'jp' else value
    if not channel or not material:
        return '频道或素材未设置语种'
    if canonical(channel) != canonical(material):
        return '语种不符（频道 %s，素材 %s）' % (channel, material)
    return ''


def import_index(c, key):
    if key[1]:
        return reservations(c, *key)[key[1]]
    # A global item can only be routed once, including across import batches.
    return {('material', r[0]): 'global' for r in c.execute("""
            SELECT material_id FROM youtube_channel_pool_item WHERE tenant=? AND global_pool=1
            AND state IN ('pending','creating','bound')""", (key[0],))}


def classify(row):
    state = row['state']
    if state == 'pending':
        return 'pending', '待发布'
    if state == 'creating':
        return 'processing', '准备任务中'
    if state in ('removed', 'failed'):
        return 'failed', '已移除' if state == 'removed' else '准备失败'
    if row['public_status'] == 'succeeded' or row['video_state'] == 'published':
        if row['comment_status'] in ('failed', 'unknown'):
            return 'published', '已公开 · 首评需处理'
        return 'published', '已公开'
    if row['unknown_outcome'] or row['status'] == 'unknown':
        return 'failed', '结果待核对'
    if row['status'] == 'cancelled' or row['phase'] == 'cancelled' or row['schedule_status'] == 'cancelled':
        return 'failed', '已取消'
    if row['status'] == 'schedule_missed' or row['phase'] == 'schedule_missed' or row['schedule_status'] == 'missed':
        return 'failed', '错过预约'
    if row['status'] in ('failed', 'partial_failed') or row['phase'] in ('enqueue_failed', 'generation_failed'):
        return 'failed', '发布异常' if row['status'] else '提交失败' if row['phase'] == 'enqueue_failed' else '封面生成失败'
    if row['status']:
        return 'processing', {'scheduled': '已预约', 'schedule_pending': '预约核对中',
                              'processing': '视频处理中'}.get(row['status'], '上传发布中')
    if row['phase'] in ('review', 'queued_generation', 'generating') and row['publish_at'] and row['publish_at'] <= iso(utc()):
        return 'failed', '错过预约'
    return 'processing', {'queued_generation': '等待生成封面', 'generating': '封面生成中',
                          'review': '待审核封面', 'enqueue_pending': '等待提交发布'}.get(row['phase'], '处理中')


def release_claims(c, tenant, *, shared, channel_id=None):
    """Release only uncommitted reservations. A bound task keeps its slot and receipts."""
    where = "tenant=? AND global_pool=? AND state='creating'"
    args = [tenant, int(shared)]
    if channel_id is not None:
        where += " AND channel_id=?"
        args.append(channel_id)
    c.execute(f"""DELETE FROM youtube_channel_pool_slot WHERE item_id IN
                  (SELECT id FROM youtube_channel_pool_item WHERE {where})""", args)
    clear_target = "channel_id='',channel_name='',assignment=''," if shared else ""
    c.execute(f"""UPDATE youtube_channel_pool_item SET {clear_target}state='pending',slot=NULL,
                  claim=NULL,lease_until=0,request=NULL,reason='' WHERE {where}""", args)


class ChannelPool:
    def __init__(self, workflow):
        self.workflow = workflow
        with workflow.db() as c:
            c.executescript(SCHEMA)
        with workflow.db(True) as c:
            if not any(row[1] == 'production_template' for row in c.execute('PRAGMA table_info(youtube_channel_pool)')):
                c.execute("ALTER TABLE youtube_channel_pool ADD COLUMN production_template TEXT NOT NULL DEFAULT 'channel'")

            fields = {row[1] for row in c.execute('PRAGMA table_info(youtube_channel_pool_item)')}
            for name in ('content_id','app_id','assignment','channel_name','global_pool','pin_order'):
                if name not in fields:
                    kind = "INTEGER NOT NULL DEFAULT 0" if name in ('global_pool','pin_order') else "TEXT NOT NULL DEFAULT ''"
                    c.execute('ALTER TABLE youtube_channel_pool_item ADD COLUMN ' + name + ' ' + kind)
            c.execute("""CREATE UNIQUE INDEX IF NOT EXISTS yt_pool_content
                         ON youtube_channel_pool_item(tenant,channel_id,content_id)
                         WHERE channel_id<>'' AND content_id<>'' AND state IN ('pending','creating')""")
            c.execute("""CREATE UNIQUE INDEX IF NOT EXISTS yt_global_material ON youtube_channel_pool_item(tenant,material_id)
                         WHERE global_pool=1 AND state IN ('pending','creating','bound')""")

    @staticmethod
    def empty_summary():
        return dict(enabled=False, production_template='channel', times=[], version=0, pending=0, next_at='', reason='')

    @staticmethod
    def summary(row):
        times = json.loads(row['times'])
        slots = upcoming(times, utc()) if row['enabled'] else []
        return dict(enabled=bool(row['enabled']), production_template=row['production_template'], times=times, version=row['version'],
                    pending=row['pending'], next_at=slots[0] if slots else '', reason=row['reason'])

    def summaries(self, tenant):
        with self.workflow.db() as c:
            return {r['channel_id']: self.summary(r) for r in c.execute("""SELECT p.*,
                (SELECT count(*) FROM youtube_channel_pool_item i WHERE i.tenant=p.tenant
                   AND i.channel_id=p.channel_id AND i.state='pending') pending
                FROM youtube_channel_pool p WHERE p.tenant=?""", (tenant,))}

    def listing(self, actor, local_id, tab, page):
        if tab not in ('pending', 'processing', 'published', 'failed', 'slots') or not 1 <= page <= 100000:
            raise WorkflowError('invalid_filter', '请选择有效的状态和页码')
        channel = self.workflow._template_channel(actor, local_id)
        key = (actor['tenant_key'], channel['channel_id'])
        template = self.workflow.channel_templates.get(*key)
        with self.workflow.db() as c:
            c.execute('BEGIN')
            pool = c.execute("SELECT * FROM youtube_channel_pool WHERE tenant=? AND channel_id=?", key).fetchone()
            counts = dict.fromkeys(('pending', 'processing', 'published', 'failed', 'slots'), 0)
            counts['slots'] = c.execute('SELECT count(*) FROM youtube_channel_pool_slot WHERE tenant=? AND channel_id=?', key).fetchone()[0]
            items = []
            slot_status = {}
            start = (page - 1) * 50
            query = """SELECT i.id,i.name,i.material_id,i.content_id,i.language,i.owner,i.owner_name,i.reason,i.slot,
               i.preparation_id,i.state,p.state phase,json_extract(p.body,'$.error.message') prep_error,
               coalesce(nullif(l.publish_at,''),json_extract(p.body,'$.publish_at')) publish_at,
               l.status,l.video_state,l.comment_status,l.public_status,l.video_id,l.video_published_at_utc,
               l.unknown_outcome,l.schedule_status,l.error_message
               FROM youtube_channel_pool_item i LEFT JOIN youtube_auto_preparation p ON p.id=i.preparation_id
               LEFT JOIN drama_youtube_publish l ON l.preparation_id=p.id AND l.workflow='reviewed_thumbnail'
               WHERE i.tenant=? AND i.channel_id=? AND i.global_pool=0 ORDER BY """
            query += 'i.position' if tab == 'pending' else 'i.id DESC'
            for row in c.execute(query, key):
                group, label = classify(row)
                if tab == 'slots' and row['slot']:
                    slot_status[row['slot']] = label
                counts[group] += 1
                if tab != group or not start < counts[group] <= start + 50:
                    continue
                owner = actor['user_id'] == row['owner'] or actor.get('role') == 'admin'
                item = {k: row[k] for k in ('id', 'material_id', 'content_id', 'name', 'language', 'owner_name', 'slot', 'reason')}
                item.update(label=label, task_id=row['preparation_id'] if owner else '',
                            publish_at=row['publish_at'], warning=language_warning(template['language'], row['language']))
                if group == 'failed' and owner:
                    item['reason'] = item['reason'] or row['error_message'] or row['prep_error'] or ''
                if group == 'published':
                    item.update(video_id=row['video_id'], published_at=row['video_published_at_utc'])
                items.append(item)
            if tab == 'slots':
                for row in c.execute("""SELECT s.at_utc slot,s.reason,i.name,i.material_id,i.state,
                          i.owner,i.preparation_id,i.global_pool FROM youtube_channel_pool_slot s
                          LEFT JOIN youtube_channel_pool_item i ON s.item_id=i.id
                          WHERE s.tenant=? AND s.channel_id=? ORDER BY s.at_utc DESC LIMIT 50 OFFSET ?""", (*key, start)):
                    owner = actor['user_id'] == row['owner'] or actor.get('role') == 'admin'
                    items.append(dict(slot=row['slot'], name=row['name'], material_id=row['material_id'],
                                      task_id=row['preparation_id'] if owner else '',
                                      label='全局池已安排' if row['global_pool'] else row['reason'] or slot_status.get(row['slot'], '准备任务中')))
        info = self.summary(dict(pool, pending=counts['pending'])) if pool else self.empty_summary()
        return dict(channel_id=key[1], pool=info, counts=counts, items=items, page=page,
                    language=template['language'], channel_production=template['production_template'], cover_ready=bool(template['cover_requirements_template']))

    @staticmethod
    def version(c, key, payload):
        if not key[1]:
            return  # global previews are immutable batches independent of scheduling edits
        row = c.execute("SELECT * FROM youtube_channel_pool WHERE tenant=? AND channel_id=?", key).fetchone()
        version = payload.get('expected_version')
        if type(version) is not int or version != (row['version'] if row else 0):
            raise WorkflowError('pool_conflict', '素材池已更新，请刷新后再操作', 409)
        return row

    def preview(self, actor, key, data):
        from .regular_media import editor_object_sha
        ids = data.get('material_ids')
        if not isinstance(ids, list) or not 1 <= len(ids) <= 200:
            raise WorkflowError('invalid_ids', '每次请输入 1 至 200 个素材 ID')
        valid, skipped, seen = [], [], set()
        for raw in ids:
            mid = raw.strip() if isinstance(raw, str) else ''
            if not MID.fullmatch(mid) or mid in seen:
                skipped.append(dict(material_id=mid[:60], reason='重复输入' if mid in seen else '请输入正整数素材 ID'))
            else:
                valid.append(mid)
                seen.add(mid)
        with self.workflow.db() as c:
            self.version(c, key, data)
        cards = self.workflow.source.pool_cards(valid) if valid else {}
        template = self.workflow.channel_templates.get(*key)
        accepted = []
        token = uuid.uuid4().hex
        with self.workflow.db() as c:
            self.version(c, key, data)
            index = import_index(c, key)
            accepted_ids = set()
            for mid in valid:
                card = cards.get(mid)
                cid = content(card.get('content_id')) if card else ''
                if not key[1] and ('material', mid) in index:
                    error = '该素材已在全局池中或已分配'
                elif not card:
                    error = '素材不存在或不在可发布范围'
                elif editor_object_sha(card['url']):
                    error = '剪辑定稿请使用普通视频发布'
                elif not cid:
                    error = '缺少内容 ID，无法按剧去重'
                elif key[1] and cid in accepted_ids:
                    error = '本批次已有同一部剧'
                elif key[1] and conflict(index, cid, mid):
                    error = conflict(index, cid, mid)
                else:
                    accepted_ids.add(cid)
                    warning = language_warning(template['language'], card.get('language')) if key[1] else (
                        '' if card.get('language') else '缺少语种，暂时无法分配')
                    accepted.append(dict(material_id=mid, name=card['name'], language=card.get('language', ''),
                        fingerprint=fingerprint(card), content_id=cid, app_id=card.get('app_id',''), warning=warning))
                    continue
                skipped.append(dict(material_id=mid, reason=error))
        with self.workflow.db(True) as c:
            self.version(c, key, data)
            c.execute("DELETE FROM youtube_channel_pool_import WHERE accepted=0 AND expires<?", (time.time(),))
            if accepted:
                c.execute("INSERT INTO youtube_channel_pool_import VALUES(?,?,?,?,?,?,?,?,0)",
                          (token, *key, actor['user_id'], data['expected_version'] if key[1] else 0, template['version'],
                           json.dumps(accepted, ensure_ascii=False), time.time() + 900))
        return dict(preview_id=token, skipped=skipped, items=[dict(material_id=r['material_id'], name=r['name'],
            language=r['language'], content_id=r['content_id'], warning=r['warning']) for r in accepted])

    def admit(self, c, actor, key, data):
        token = str(data.get('preview_id', ''))
        preview = c.execute("""SELECT * FROM youtube_channel_pool_import WHERE id=? AND tenant=?
                               AND channel_id=? AND owner=?""", (token, *key, actor['user_id'])).fetchone()
        if not preview or (not preview['accepted'] and preview['expires'] < time.time()):
            raise WorkflowError('preview_expired', '预览已过期，请重新校验素材', 409)
        if preview['accepted']:
            return False
        self.version(c, key, data)
        template = c.execute('SELECT version FROM youtube_channel_template WHERE tenant=? AND channel_id=?', key).fetchone()
        if key[1] and (preview['version'] != data['expected_version'] or (template[0] if template else 0) != preview['template_version']):
            raise WorkflowError('stale_preview', '频道模板或队列已变更，请重新校验', 409)
        rows = json.loads(preview['items'])
        if any(not r.get('content_id') for r in rows):
            raise WorkflowError('stale_preview', '去重规则已更新，请重新预览', 409)
        index = import_index(c, key)
        if key[1] and any(conflict(index,r['content_id'],r['material_id']) for r in rows):
            raise WorkflowError('history_changed', '同频道发布记录已变化，请重新校验', 409)
        if not key[1]:
            rows = [r for r in rows if ('material',r['material_id']) not in index]
        pos = c.execute('SELECT coalesce(max(position),0) FROM youtube_channel_pool_item WHERE tenant=? AND channel_id=?', key).fetchone()[0]
        c.executemany("""INSERT INTO youtube_channel_pool_item(tenant,channel_id,material_id,name,language,
                 fingerprint,confirmed_public_id,owner,owner_name,created_at,position,content_id,app_id,global_pool)
                 VALUES(?,?,?,?,?,?,0,?,?,?,?,?,?,?)""",
              [(*key, r['material_id'], r['name'], r['language'], r['fingerprint'],
                actor['user_id'], actor.get('name') or actor['user_id'], iso(utc()), pos + n,
                r['content_id'],r['app_id'],int(not key[1]))
               for n, r in enumerate(rows, 1)])
        c.execute("UPDATE youtube_channel_pool_import SET accepted=1 WHERE id=?", (token,))
        return len(rows) if not key[1] else True

    @staticmethod
    def reorder(c, key, action, data):
        ids = data.get('item_ids') if action == 'remove' else [data.get('item_id')]
        if (not isinstance(ids, list) or not 1 <= len(ids) <= 200
                or any(type(i) is not int or not 0 < i < 2**63 for i in ids) or len(set(ids)) != len(ids)):
            raise WorkflowError('invalid_items', '请先选择要操作的待发布项')
        shared = not key[1]
        rows = c.execute("""SELECT id,position,pin_order FROM youtube_channel_pool_item
                            WHERE tenant=? AND channel_id=? AND global_pool=? AND state='pending'
                            ORDER BY pin_order DESC,position,id""", (*key, int(shared))).fetchall()
        positions = {r['id']: i for i, r in enumerate(rows)}
        if any(i not in positions for i in ids):
            raise WorkflowError('pool_item_changed', '该素材已不在当前待分配队列，请刷新后重试', 409)
        if action == 'remove':
            c.executemany("UPDATE youtube_channel_pool_item SET state='removed' WHERE id=?", [(i,) for i in ids])
            return
        i = positions[ids[0]]
        direction = data.get('direction')
        if shared and direction in ('pin', 'unpin'):
            # The caller checked the pool version under the same write lock.
            # Keep the ordinary position intact so unpin restores it.
            order = data['expected_version'] + 1 if direction == 'pin' else 0
            c.execute("UPDATE youtube_channel_pool_item SET pin_order=? WHERE id=?", (order, ids[0]))
            return
        offset = {'up': -1, 'down': 1}.get(str(direction))
        pinned = bool(rows[i]['pin_order'])
        if (not offset or not 0 <= i + offset < len(rows)
                or bool(rows[i + offset]['pin_order']) != pinned):
            raise WorkflowError('invalid_move', '该素材已在队列边界')
        other = rows[i + offset]
        field = 'pin_order' if pinned else 'position'
        c.executemany(f"UPDATE youtube_channel_pool_item SET {field}=? WHERE id=?",
                      [(other[field], ids[0]), (rows[i][field], other['id'])])

    def change(self, actor, local_id, action, data):
        if not isinstance(data, dict):
            raise WorkflowError('invalid_request', '请求格式无效')
        channel = self.workflow._template_channel(actor, local_id)
        key = (actor['tenant_key'], channel['channel_id'])
        if data.get('channel_id') != key[1]:
            raise WorkflowError('channel_identity_changed', '频道身份已变化，请刷新频道列表', 409)
        if action == 'items/preview':
            return self.preview(actor, key, data)
        if action == 'enable':
            if not self.workflow.enabled:
                raise WorkflowError('feature_disabled', 'YouTube 自动发布未启用', 409)
            template = self.workflow.channel_templates.get(*key)
            if not template['cover_requirements_template']:
                raise WorkflowError('cover_required', '请先在频道模板中填写 AI 封面要求', 409)
            if self.workflow.channel_directory:
                fresh = self.workflow.channel_directory.validate(actor, local_id, comment=bool(template['comment_template']))
            else:
                fresh = channel
            if not fresh.get('eligible') or fresh['channel_id'] != key[1]:
                raise WorkflowError('channel_unavailable', '频道暂不可发布，请刷新授权', 409)
        with self.workflow.db(True) as c:
            require_listed(c, *key)
            c.execute("INSERT OR IGNORE INTO youtube_channel_pool(tenant,channel_id,local_id) VALUES(?,?,?)",
                      (*key, local_id))
            if action == 'items':
                if not self.admit(c, actor, key, data):
                    return {'ok': True, 'replayed': True}
            else:
                row = self.version(c, key, data)
                if action == 'settings':
                    times = data.get('times')
                    if (not isinstance(times, list) or not 1 <= len(times) <= 1440
                            or not all(isinstance(t, str) and HHMM.fullmatch(t) for t in times)
                            or len(times) != len(set(times))):
                        raise WorkflowError('invalid_times', '请按 HH:mm 填写不重复的北京时间')
                    from .production import selection
                    production = data.get('production_template', row['production_template'])
                    if production != 'channel':
                        production = selection(production)
                    c.execute('UPDATE youtube_channel_pool SET times=?,production_template=?,checked_at=? WHERE tenant=? AND channel_id=?',
                              (json.dumps(sorted(times)), production, iso(utc()), *key))
                elif action in ('pause', 'enable'):
                    if action == 'enable' and not json.loads(row['times']):
                        raise WorkflowError('times_required', '请先保存发布时间')
                    if action == 'pause':
                        release_claims(c, key[0], shared=False, channel_id=key[1])
                    c.execute("""UPDATE youtube_channel_pool SET enabled=?,checked_at=?,reason=''
                                 WHERE tenant=? AND channel_id=?""", (int(action == 'enable'), iso(utc()), *key))
                elif action in ('move', 'remove'):
                    self.reorder(c, key, action, data)
                else:
                    raise WorkflowError('not_found', '操作不存在', 404)
            c.execute("""UPDATE youtube_channel_pool SET version=version+1,updated_by=?,local_id=?
                         WHERE tenant=? AND channel_id=?""", (actor['user_id'], local_id, *key))
        return {'ok': True}

    @staticmethod
    def check_source(item, channel, material):
        if item['channel_id'] != channel['channel_id']:
            raise WorkflowError('channel_identity_changed', '频道身份已改变，请核对授权', 409)
        if fingerprint(material) != item['fingerprint']:
            raise WorkflowError('material_changed', '素材文件或归属已改变，请重新入池', 409)

    @staticmethod
    def bind(c, item, task_id):
        """Same transaction as preparation insertion; no external calls under the lock."""
        valid = c.execute("""UPDATE youtube_channel_pool_item SET state='bound',preparation_id=?,lease_until=0,
                   claim=NULL,reason='' WHERE id=? AND claim=? AND state='creating'""",
                   (task_id, item['id'], item['claim'])).rowcount
        if valid != 1:
            raise WorkflowError('claim_changed', '时点已处理，请查看原任务', 409)
        ChannelPool.check_availability(c, item)
        if item['slot'] <= iso(utc()):
            raise WorkflowError('publish_at_past', '已错过预约时间', 409)

    @staticmethod
    def check_availability(c, item):
        ensure_free(c, item)
