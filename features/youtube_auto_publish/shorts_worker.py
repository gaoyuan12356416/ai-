"""One recoverable preparation lane, using the existing YouTube publishing owner."""
from datetime import timedelta, datetime
import json
import logging
import random
import threading
import time

from . import shorts_store as db
from .channel_pool import utc, iso, BJ
from .pool_profiles import language
from .shorts_copy import generate
from .shorts_preflight import reconcile
from .shorts_plan import execute, source_for
from .templates import WorkflowError

LOG = logging.getLogger(__name__)


def upcoming(t, local, now):
    schedule = t['config']['schedule']
    today = now.astimezone(BJ).replace(hour=0,minute=0,second=0,microsecond=0)
    for day in (today,today+timedelta(days=1)):
        if schedule['mode']=='random':
            seed = db.sha([t['id'],local,day.date().isoformat()])
            minutes = sorted(random.Random(seed).sample(range(1440),schedule['daily_count']))
        else:
            minutes = [int(s[:2])*60+int(s[3:]) for s in schedule['times']]
        for minute in minutes:
            slot = day+timedelta(minutes=minute)
            if now < slot <= now+timedelta(hours=24):
                yield iso(slot)


def pool_due(t,local,now):
    """Allow a few scans for an authorization refresh or a busy scheduler.
    Never backfill times before the template was enabled or last edited.
    """
    for slot in upcoming(t,local,now-timedelta(minutes=5)):
        if slot > iso(now):
            break
        if slot >= t['updated_at']:
            yield slot


def continuation(c,t,local,slot,*,immediate=False):
    channel = t['config']['channel_map'][local]
    series = c.execute("""SELECT id FROM youtube_shorts_series WHERE active=1 AND template_id=? AND channel_id=?
                        ORDER BY id LIMIT 1""",(t['id'],channel)).fetchone()
    if not series:
        return False
    jobs = c.execute("""SELECT j.task_id,j.state,j.run_id,l.video_id,l.public_status,l.video_state
        FROM youtube_shorts_job j LEFT JOIN drama_youtube_publish l ON l.preparation_id=j.task_id
        AND l.workflow='reviewed_thumbnail' WHERE j.series=? ORDER BY episode""",(series[0],)).fetchall()
    for job in jobs:
        if job['state']=='waiting':
            if c.execute("SELECT 1 FROM youtube_shorts_job WHERE channel_id=? AND scheduled_at=?",(channel,slot)).fetchone():
                return True
            if c.execute("SELECT 1 FROM youtube_channel_pool_slot WHERE channel_id=? AND at_utc=?",(channel,slot)).fetchone():
                return True
            db.reserve_time(c,t['tenant'],channel,slot)
            c.execute("""UPDATE youtube_shorts_job SET scheduled_at=?,state='pending',
                      candidate=CASE WHEN ? THEN json_set(candidate,'$.pool_trigger_at',?) ELSE candidate END
                      WHERE task_id=?""",('' if immediate else slot,immediate,slot,job['task_id']))
            c.execute("INSERT INTO youtube_shorts_slot VALUES(?,?,?,?)",(t['id'],local,slot,job['run_id']))
            return True
        if job['video_state']!='published' or job['public_status']!='succeeded' or not job['video_id']:
            return True
    c.execute('UPDATE youtube_shorts_series SET active=0 WHERE id=?',(series[0],))
    return False


def plan(w,resolve,now):
    with w.db() as c:
        templates = [db.present(r) for r in c.execute("SELECT * FROM youtube_shorts_template WHERE enabled=1")]
    for t in templates:
        try:
            actor = resolve(t)
            groups = {}
            pool = t['config']['model']=='pool'
            for local in t['config']['channel_ids']:
                due = list(pool_due(t,local,now)) if pool else None
                if pool and not due:
                    continue
                boundary = iso(now-timedelta(minutes=5)) if pool else iso(now)
                with w.db() as c:
                    used = set(r[0] for r in c.execute("""SELECT at_utc FROM youtube_shorts_slot
                        WHERE template_id=? AND local_id=? AND at_utc>?""",(t['id'],local,boundary)))
                    channel = t['config']['channel_map'][local]
                    used.update(r[0] for r in c.execute("""SELECT at_utc FROM youtube_channel_pool_slot
                        WHERE tenant=? AND channel_id=? AND at_utc>?""",(t['tenant'],channel,boundary)))
                slots = due if pool else upcoming(t,local,now)
                for slot in slots:
                    if slot in used:
                        continue
                    with w.db(True) as c:
                        current = db.template(w,c,actor,t['id'],t['version'])
                        if not current['enabled'] or continuation(c,t,local,slot,immediate=pool):
                            break
                    groups.setdefault(slot,[]).append(local)
                    if not pool:
                        break
            source = source_for(w,actor) if groups else None
            for slot,locals_ in sorted(groups.items()):
                op = 'schedule-'+db.sha([t['id'],t['version'],slot,locals_])
                execute(w,actor,t['id'],dict(version=t['version'],operation_id=op,
                        mode='template',channel_ids=locals_,publish_at='' if pool else slot),
                        commit=True,automatic=True,source=source,now=now,trigger_at=slot if pool else '')
        except Exception as exc:
            LOG.warning('Shorts schedule %s %s',t['id'],type(exc).__name__)
            with w.db(True) as c:
                c.execute('UPDATE youtube_shorts_template SET notice=? WHERE id=? AND version=?',
                          (str(exc)[:180] if isinstance(exc,WorkflowError) else '排期异常，稍后重试',t['id'],t['version']))


def prepare(w,resolve):
    with w.db(True) as c:
        row = c.execute("""SELECT j.*,r.config,r.tenant,r.owner,k.code FROM youtube_shorts_job j
            JOIN youtube_shorts_run r ON r.id=j.run_id JOIN youtube_shorts_code k ON k.task_id=j.task_id
            WHERE j.state IN ('pending','preparing') AND j.lease_until<?
            ORDER BY j.scheduled_at,j.rowid LIMIT 1""",(time.time(),)).fetchone()
        if not row:
            return False
        job = dict(row)
        task = job['task_id']
        if c.execute('SELECT 1 FROM youtube_auto_preparation WHERE id=?',(task,)).fetchone():
            c.execute("UPDATE youtube_shorts_job SET state='queued',reason='' WHERE task_id=?",(task,))
            return True
        lease = time.time()+900
        c.execute("UPDATE youtube_shorts_job SET state='preparing',lease_until=? WHERE task_id=?",(lease,task))
    try:
        actor = resolve(job)
        mid = job['material_id']
        m = w.source.get(mid)
        meta,cfg = json.loads(job['candidate']),json.loads(job['config'])
        db.check(str(m['app_id'])=='1479' and str(m['content_id'])==job['content_id'] and
                 str(m['id'])==mid and m.get('drama_status')=='matched'
                 and m['url']==meta['source_url'] and language(m['language'])==job['language'],
                 '素材、剧目或语言已变化，未提交发布')
        ch = w.channel_templates.get(job['tenant'],job['channel_id'])
        db.check(language(ch.get('language'))==job['language'],'频道语言已变化，未提交发布')
        auto = cfg['cover_mode']=='auto'
        copy = json.loads(job['copy']) if job['copy'] else generate(cfg,job['code'],m,job['language'])
        with w.db(True) as c:
            if not c.execute("UPDATE youtube_shorts_job SET copy=? WHERE task_id=? AND lease_until=?",
                             (db.dump(copy),task,lease)).rowcount:
                return True
        payload = dict(operation_id='yt-shorts-'+db.sha([job['run_id'],mid]),material_id=mid,
            channel_id=job['local_id'],title_template=copy['title'],description_template=copy['description'],
            comment_template='',cover_source='auto' if auto else 'ai',publish_at=job['scheduled_at'],
            requirements='' if auto else ch.get('cover_requirements_template',''))
        w.create_task(actor,payload,shorts=job)
        state = 'queued'
        reason = copy.get('reason') or ('AI 生成文案' if copy.get('source')=='ai' else '模板文案')
    except Exception as exc:
        state = 'failed'
        reason = str(exc)[:200] if isinstance(exc,WorkflowError) else '准备失败，请核对素材与频道后重试'
        LOG.warning('Shorts preparation task=%s type=%s', task,type(exc).__name__)
    with w.db(True) as c:
        c.execute('UPDATE youtube_shorts_job SET state=?,reason=?,lease_until=0 WHERE task_id=? AND lease_until=?',
                  (state,reason,task,lease))
    return True


def retry(w,actor,rid,task,at=None,release=False):
    with w.db(True) as c:
        run = c.execute('SELECT tenant,owner FROM youtube_shorts_run WHERE id=?',(rid,)).fetchone()
        w._allowed(actor,run)
        job = c.execute("""SELECT * FROM youtube_shorts_job WHERE task_id=? AND run_id=?
             AND NOT EXISTS(SELECT 1 FROM youtube_auto_preparation WHERE id=?)
             AND NOT EXISTS(SELECT 1 FROM drama_youtube_publish WHERE preparation_id=?)""",(task,rid,task,task)).fetchone()
        db.check(job and (job['state']=='failed' or (release and job['state']=='waiting')),
                 '任务已进入发布流程，请通过原任务核对或重试','already_prepared',409)
        if release:
            db.move_slot(c,task,'',cancel=True)
            c.execute("UPDATE youtube_shorts_job SET state='cancelled',reason='已释放预留' WHERE task_id=?",(task,))
        else:
            from .scheduling import normalize_publish_at
            if job['scheduled_at']:
                slot = normalize_publish_at(at or job['scheduled_at'],future=True)
                db.move_slot(c,task,slot)
            c.execute("UPDATE youtube_shorts_job SET state='pending',reason='',lease_until=0 WHERE task_id=?",(task,))
    return db.runs(w,actor,rid)


class Planner:
    def __init__(self,w,resolve,enabled):
        self.stop = threading.Event()
        self.threads = []
        def loop(schedules):
            while not self.stop.is_set():
                delay = 60 if schedules else 5
                try:
                    if w.enabled and enabled():
                        if schedules:
                            plan(w,resolve,utc())
                            reconcile(w)
                        elif prepare(w,resolve):
                            delay = .2
                except Exception as exc:
                    LOG.warning('Shorts scan failed type=%s',type(exc).__name__)
                self.stop.wait(delay)
        for lane in (False,True):
            t = threading.Thread(target=loop,args=(lane,),name='yt-shorts-'+str(lane))
            t.start()
            self.threads.append(t)

    def close(self):
        self.stop.set()
        for t in self.threads:
            t.join()
