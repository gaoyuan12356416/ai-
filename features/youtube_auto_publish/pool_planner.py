"""Roll forward the Beijing-day schedule in the existing YouTube worker."""
import json
import logging
import threading
import time
import uuid
from datetime import datetime, timedelta

from .channel_pool import iso, upcoming, utc
from .templates import DEFAULT_DESCRIPTION, WorkflowError

LOG = logging.getLogger(__name__)


def current_operator(app, workflow, item, *, shorts=False):
    with workflow.db() as c:
        row = c.execute("""SELECT tenant_key,user_id,open_id,name,role,permissions_json FROM drama_admin_user
                           WHERE tenant_key=? AND user_id=? AND status='active'""",
                        (item['tenant'], item['owner'])).fetchone()
    if row:
        actor = dict(row)
        actor['permissions'] = app.normalize_user_permissions(actor.pop('permissions_json'), actor['role'])
        actor['is_admin'] = actor['role'] == 'admin'
        nav = app.load_navigation_config()
        module, key = ('youtube_shorts','youtubeShorts') if shorts else ('youtube_auto_publish','youtubeAutoPublish')
        if (app.has_module_permission(actor, module)
                and app.navigation_item_access(actor, key, nav)['allowed']):
            actor.pop('permissions')
            return actor
    raise WorkflowError('operator_unavailable', '入池人已无 YouTube 发布权限', 403)


class PoolPlanner:
    def __init__(self, workflow, resolve, *, clock=utc, enabled=lambda: True):
        self.workflow, self.resolve = workflow, resolve
        self.clock, self.enabled = clock, enabled
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self.run, name='youtube-channel-pools')

    def run(self):
        from .pool_profiles import refresh_loop
        threading.Thread(target=refresh_loop,args=(self.workflow,self.stop),
                         name='youtube-pool-profiles',daemon=True).start()
        while not self.stop.is_set():
            try:
                self.tick()
            except Exception:
                LOG.error('YouTube pool scan failed')
            self.stop.wait(60)

    def close(self):
        self.stop.set()
        self.thread.join()

    def active(self):
        return self.workflow.enabled and self.enabled() and not self.stop.is_set()

    def tick(self):
        if not self.active():
            return
        with self.workflow.db() as c:
            keys = [tuple(r) for r in c.execute('SELECT tenant,channel_id FROM youtube_channel_pool WHERE enabled=1')]
        # Round robin. A long queue or a bad material must not monopolize a pass.
        while keys and self.active():
            again = []
            for key in keys:
                if not self.active():
                    return
                try:
                    item = self.claim(key)
                    if item and self.prepare(key, item):
                        again.append(key)
                except Exception as exc:
                    LOG.error('YouTube pool channel=%s scan failed type=%s', key[1], type(exc).__name__)
            keys = again
        from .global_planner import plan
        with self.workflow.db() as c:
            tenants = [r[0] for r in c.execute("SELECT tenant FROM youtube_global_pool WHERE enabled=1")]
        for tenant in tenants:
            if not self.active():
                break
            try:
                plan(self,tenant)
            except Exception as exc:
                LOG.error('YouTube global scan failed type=%s',type(exc).__name__)

    def claim(self, key):
        w, now = self.workflow, self.clock()
        stamp = iso(now)
        with w.db(True) as c:
            pool = c.execute('SELECT * FROM youtube_channel_pool WHERE tenant=? AND channel_id=? AND enabled=1', key).fetchone()
            if not pool:
                return
            times = json.loads(pool['times'])
            if pool['checked_at'] and pool['checked_at'] < stamp:
                # Record elapsed empty slots only. Never create a task in the past.
                last = datetime.fromisoformat(pool['checked_at'].replace('Z', '+00:00'))
                while last < now:
                    for at in upcoming(times, last):
                        if at > stamp:
                            break
                        c.execute("""INSERT OR IGNORE INTO youtube_channel_pool_slot(tenant,channel_id,at_utc,reason)
                                     VALUES(?,?,?,'未安排 · 已过时点')""", (*key, at))
                    last += timedelta(days=1)
                c.execute('UPDATE youtube_channel_pool SET checked_at=? WHERE tenant=? AND channel_id=?', (stamp, *key))
            inflight = c.execute("""SELECT * FROM youtube_channel_pool_item WHERE tenant=? AND channel_id=?
                                    AND global_pool=0 AND state='creating' ORDER BY slot LIMIT 1""", key).fetchone()
            if inflight:
                if inflight['lease_until'] > time.time():
                    return
                if inflight['slot'] <= stamp:
                    c.execute("""UPDATE youtube_channel_pool_item SET state='failed',reason='已错过预约时间',
                                 claim=NULL WHERE id=?""", (inflight['id'],))
                    c.execute("UPDATE youtube_channel_pool_slot SET reason='已错过预约时间' WHERE item_id=?", (inflight['id'],))
                    c.execute("UPDATE youtube_channel_pool SET reason='' WHERE tenant=? AND channel_id=?", key)
                    inflight = None
            if inflight:
                item_id = inflight['id']
            else:
                occupied = {r[0] for r in c.execute("""SELECT at_utc FROM youtube_channel_pool_slot
                                WHERE tenant=? AND channel_id=? AND at_utc>?""", (*key, stamp))}
                slot = next((at for at in upcoming(times, now) if at not in occupied), None)
                if not slot:
                    return
                row = c.execute("""SELECT id,material_id FROM youtube_channel_pool_item
                               WHERE tenant=? AND channel_id=? AND state='pending' ORDER BY position LIMIT 1""", key).fetchone()
                if not row:
                    return
                template = c.execute("SELECT * FROM youtube_channel_template WHERE tenant=? AND channel_id=?",key).fetchone()
                setting = c.execute('SELECT description FROM youtube_auto_setting WHERE tenant=?', (key[0],)).fetchone()
                if not template:
                    template = w.channel_templates.empty(key[1])
                description = template['description_template'] or (setting[0] if setting else DEFAULT_DESCRIPTION)
                if not template['cover_requirements_template'] or not description:
                    c.execute("""UPDATE youtube_channel_pool SET enabled=0,version=version+1,reason='请补齐频道封面要求和描述后再启用'
                                 WHERE tenant=? AND channel_id=?""", key)
                    return
                item_id = row['id']
                request = dict(operation_id='youtube-pool-' + uuid.uuid4().hex, material_id=row['material_id'],
                               channel_id=pool['local_id'], publish_at=slot, title_template=template['title_template'] or '{name}',
                               production_template=(template['production_template'] if pool['production_template'] == 'channel'
                                                    else pool['production_template']),
                               description_template=description, comment_template=template['comment_template'],
                               requirements=template['cover_requirements_template'], cover_source='ai')
                c.execute("""INSERT INTO youtube_channel_pool_slot(tenant,channel_id,at_utc,item_id)
                             VALUES(?,?,?,?)""", (*key, slot, item_id))
                c.execute("""UPDATE youtube_channel_pool_item SET state='creating',slot=?,request=?,reason='' WHERE id=?""",
                          (slot, json.dumps(request, ensure_ascii=False), item_id))
                c.execute('UPDATE youtube_channel_pool SET version=version+1 WHERE tenant=? AND channel_id=?', key)
            c.execute("UPDATE youtube_channel_pool_item SET claim=?,lease_until=? WHERE id=?",
                      (uuid.uuid4().hex, time.time() + 300, item_id))
            return dict(c.execute("SELECT * FROM youtube_channel_pool_item WHERE id=?", (item_id,)).fetchone())

    def prepare(self, key, item):
        try:
            actor = self.resolve(item)
            # Avoid allocating a new tracking link for an intervening manual task.
            # The preparation transaction repeats the check to cover races.
            with self.workflow.db() as c:
                self.workflow.pools.check_availability(c, item)
            self.workflow.create_task(actor, json.loads(item['request']), pool_claim=item)
        except Exception as exc:
            code = getattr(exc, 'code', '')
            message = str(exc)[:240] if isinstance(exc, WorkflowError) else '准备服务暂不可用，稍后核对原任务'
            pause = code in ('channel_unavailable', 'channel_identity_changed', 'comment_scope_required',
                             'feature_disabled', 'material_source_unconfigured')
            transient = not isinstance(exc, WorkflowError) or exc.status >= 500 or exc.status == 429
            LOG.warning('YouTube pool item=%d preflight=%s', item['id'], code or type(exc).__name__)
            with self.workflow.db(True) as c:
                row = c.execute("SELECT state,claim FROM youtube_channel_pool_item WHERE id=?", (item['id'],)).fetchone()
                if row['state'] != 'creating' or row['claim'] != item['claim']:
                    return False  # A committed task is authoritative, including on response loss.
                if item['global_pool']:
                    from .global_planner import failure
                    failure(c,item,code,message,transient and not pause)
                    return False
                if transient and not pause:
                    c.execute("""UPDATE youtube_channel_pool_item SET reason=?,lease_until=?,claim=NULL WHERE id=?""",
                              (message, time.time() + 60, item['id']))
                    c.execute('UPDATE youtube_channel_pool SET reason=? WHERE tenant=? AND channel_id=?', (message, *key))
                    return False
                # No preparation committed. Free only this reservation and continue
                # with the next item unless the channel itself needs attention.
                c.execute("DELETE FROM youtube_channel_pool_slot WHERE item_id=?", (item['id'],))
                c.execute("""UPDATE youtube_channel_pool_item SET state=?,claim=NULL,reason=?,request=NULL,
                             lease_until=0,slot=NULL WHERE id=?""", ('pending' if pause else 'failed', message, item['id']))
                c.execute("""UPDATE youtube_channel_pool SET version=version+1,enabled=CASE WHEN ? THEN 0 ELSE enabled END,
                             reason=? WHERE tenant=? AND channel_id=?""", (pause, message if pause else '', *key))
            return not pause
        if item['global_pool']:
            return True
        with self.workflow.db(True) as c:
            c.execute("UPDATE youtube_channel_pool SET reason='' WHERE tenant=? AND channel_id=? AND reason<>''", key)
        return True
