"""Scheduled DramaWave selection and handoff, run only by the clip-batches owner."""
from collections import Counter
import hashlib
import json
import logging
import time
from datetime import datetime, timedelta

from ai_video_editing.runtime import Fault,check,owner,packed
from . import recut_publish as pub, recut_rank, recut_channels, recut_schedule, recap_board, automation
from .store import TZ, normalize
from . import romance_daily

LOG=logging.getLogger('dw-clip-daily')


def reason(exc):
    return str(getattr(exc,'message',None) or '处理异常 · '+type(exc).__name__)[:180]


def history(store,who,cfg,day,exclude=None):
    p=cfg['recut']
    cooling={'mid':set(),'rid':set()}
    with store.db() as db:
        for r in db.execute("""select r.bid,r.day,r.info,json_extract(b.config,'$.languages[0]') lang from recut_run r join batches b on b.id=r.bid
                where b.owner=? and r.day>=? and r.day<=? and json_extract(b.config,'$.style')='dw_recut'""",
                (who,(day-timedelta(days=max(p['resource_days'],p['parent_days']))).isoformat(),
                 day.isoformat())):
            if r['bid']==exclude:continue
            age=(day-datetime.fromisoformat(r['day']).date()).days
            history_info=json.loads(r['info'])
            for v in history_info.get('picks',[])+history_info.get('rejected',[]):
                if 'mid' not in v:continue
                lang=v.get('language') or r['lang']
                if cfg['languages'] and lang not in cfg['languages']:continue
                if age<p['resource_days']:
                    cooling['rid'].add(v['rid'] if cfg['languages'] else (lang,v['rid']))
                if age<p['parent_days']:cooling['mid'].add(v['mid'])
        generated={r[0] for r in db.execute("""select m.material_id from ai_youtube_final_material m
            join outputs o on m.task_id=o.id join targets t on t.id=o.target join recut_run r on t.batch=r.bid
            where m.state='ready'""")}
    return cooling,generated


def preview(store,actor,data):
    config=normalize(data)
    check(config['style']==recut_rank.STYLE,'style','请选择每日二剪')
    store.sources.product(actor,3214)
    now=datetime.now(TZ).date()
    if config['recut']['source']==recut_rank.PAID:
        dest=pub.resolve(store.sources.cat.platform,owner(actor),config)
        check(data.get('destination_version')==dest['version'],'changed','目标模板版本已变更，请刷新后重试',409)
        config['destination']=dest
        return recut_channels.plan(config,owner(actor),now,*history(store,owner(actor),config,now))
    result=recut_rank.rank(config,now,*history(store,owner(actor),config,now))
    result.pop('reserves',None)
    result['picks'] = result['picks'][:config.get('max_materials')]
    return result


def latest(db,tid):
    # A later receipt for yesterday's batch must not reorder actual executions.
    row=db.execute("""select r.*, b.created from recut_run r left join batches b on b.id=r.bid
                       where r.template=? order by coalesce(b.created,
                       datetime(r.updated,'unixepoch','+8 hours')) desc,b.rowid desc,r.rowid desc limit 1""",
                   (tid,)).fetchone()
    if not row:return {}
    info=json.loads(row['info'])
    latest=dict(day=row['day'],batch=row['bid'],stage=row['stage'],error=row['error'],
                at=row['created'] or datetime.fromtimestamp(row['updated'],TZ).strftime('%Y-%m-%d %H:%M:%S'),
                slot=row['slot'],scheduled_at=info.get('scheduled_at',''),picks=len(info.get('picks',[])))
    if info.get('channels') and row['bid']:
        summarize_delivery(latest,info,deliveries(db,row['bid']))
    return latest


def deliveries(db,bid):
    return [dict(state=r['state'],count=len(json.loads(r['pairs'])),**json.loads(r['result']))
            for r in db.execute("select * from recut_delivery where bid=? order by rowid",(bid,))]


def summarize_delivery(view, info, orders):
    """Sum posted cuts once and count distinct channels across all their orders."""
    if not info.get('channels'):
        return
    if info.get('primary'):
        orders=[d for d in orders if d.get('template')==info['primary'] and d.get('channel')=='x']
    total=len(info['channels'])
    limit=info.get('per_channel',1)
    by_account=Counter(aid for d in orders for aid in d.get('published_accounts',[]))
    posts=failed=unknown=materials=0
    exact=True
    active=False
    for d in orders:
        n=d.get('published') or 0
        posts+=n
        failed+=d.get('skipped') or 0
        unknown+=d.get('unknown') or 0
        if d['state'] in ('核对中','发布处理中','已提交','发布待核对'):
            active=True
        if not n:
            continue
        if 'published_materials' in d:
            materials+=d['published_materials']
        elif d['count']==1 or n==d.get('targets'):
            materials+=d['count']
        else:
            # Pre-upgrade partial orders have no per-material receipt count.
            exact=False
    view['totals']=dict(scanned=info.get('materials'),channels=total,posts=posts,
                         published_materials=materials if exact else None,failed=failed,unknown=unknown)
    if limit>1:
        view['totals'].update(requested=total*limit,covered=len(by_account),
                              filled=sum(n==limit for n in by_account.values()))
    if info.get('primary') or not orders or view['stage'] in ('停止交接','制作中','制作入库中','交接待重试'):
        return
    if unknown or any(d['state']=='发布待核对' for d in orders):
        view['stage']='发布待核对'
    elif active:
        view['stage']='发布处理中'
    elif posts==total*limit and (limit==1 or view['totals']['filled']==total):
        view['stage']='已发布'
    elif posts:
        view['stage']='部分发布'


def start(store,who,cfg,day,*,manual=False,supersedes=None,slot=1,scheduled_at=''):
    platform=store.sources.cat.platform
    p=cfg['recut']
    if supersedes:
        check(manual and cfg.get('edit_mode')=='parent_v1','manual','只能更正未交接的原片二剪任务')
    if manual:
        check(p['source']==recut_rank.PAID and cfg['style']==recut_rank.STYLE,
              'manual','单次执行仅支持按频道投放收入选材')
        with store.db() as db:
            prior=db.execute('select bid,stage from recut_run where template=? and day=? order by slot limit 1',
                             (cfg['id'],day.isoformat())).fetchone()
            if prior and prior['bid']!=supersedes:
                return dict(id=prior['bid'],stage=prior['stage'],existing=True)
    auto=p['source']==automation.CATALOG
    a=pub.actor_for(platform,who,'' if auto else p['channel'])
    actor=pub.public_actor(a)
    if p['source']=='romance_catalog':
        return romance_daily.scheduled(store,actor,cfg,day,slot,scheduled_at)
    if auto:
        if cfg['catalog']=='netshort':
            from .netshort import authorize
            actor=authorize(store.sources,actor)
        return automation.scheduled(store,actor,cfg,day,slot,scheduled_at)
    if p['channel']:
        check(pub.resolve(platform,who,cfg)['version']==cfg['destination']['version'],
              'changed','目标模板版本已变更，请编辑后保存',409)
    if cfg['style']==recap_board.STYLE:
        return recap_board.scheduled(store,actor,cfg,day,slot,scheduled_at)
    if p['source']==recut_rank.PAID:
        return recut_channels.start(store,actor,who,cfg,day,*history(store,who,cfg,day,supersedes),
                                    manual=manual,supersedes=supersedes,slot=slot,scheduled_at=scheduled_at)
    info=recut_rank.rank(cfg,day,*history(store,who,cfg,day))
    info.update(day=day.isoformat(),slot=slot,scheduled_at=scheduled_at)
    picks=info['picks']+info.pop('reserves')
    accepted=[]
    omitted=[]
    if picks:
        snapshot=store.preview(actor,dict(template_id=cfg['id'],version=cfg['version'],
            kind='material',rows=[dict(id=v['mid'],count=1) for v in picks]),scheduled=True)
        valid={str(t['id']):t for t in snapshot['items'] if not t.get('error') and t.get('count')==1}
        items=[]
        for r in picks:
            v=valid.get(r['mid'])
            if not v or v['content_id']!=r['cid'] or v['language']!=cfg['languages'][0]:
                omitted.append(r['mid'])
                continue
            items.append(dict(key=v['key'],count=1))
            accepted.append(r)
            if len(accepted)>=min(p['daily'],cfg.get('max_materials',p['daily'])):break
    info.update(picks=accepted,skipped=omitted)
    if accepted:
        return store.create(actor,dict(operation_id=recut_schedule.operation_id(cfg['id'],info),
                    token=snapshot['token'],items=items),recut=info)
    recut_schedule.no_batch(store,cfg,info,'原剧不可用' if omitted else '无合格素材',
                            '无法匹配素材 '+', '.join(omitted[:6]) if omitted else '')


def due(store,now):
    today=now.date()
    ready=[]
    with store.db() as db:
        settings=db.execute("""select t.owner,t.config from templates t
           where json_extract(t.config,'$.enabled')=1 and coalesce(json_extract(t.config,'$.recut.scheduled'),
              json_extract(t.config,'$.style')='dw_recut')=1
           order by t.rowid""")
        for row in settings:
            cfg=json.loads(row['config'])
            left=recut_schedule.pending(db,cfg,today)
            # Advance each template at most once per pass. Delayed selections
            # must not monopolize delivery reconciliation after an outage.
            if left and left[0][1]<=now.strftime('%H:%M'):
                ready.append((row['owner'],cfg,*left[0]))
    for who,cfg,slot,scheduled in ready:
        try:
            start(store,who,cfg,today,slot=slot,scheduled_at=scheduled)
        except Exception as exc:
            LOG.warning('Daily clip %s #%s: %s',cfg['id'],slot,type(exc).__name__)
            recut_schedule.no_batch(store,cfg,dict(day=today.isoformat(),slot=slot,scheduled_at=scheduled),
                                    '选材待重试',reason(exc))


def eligible(store,bid,assignments=None,*,product=3214):
    from .sources import PRODUCTS
    catalog = PRODUCTS[product]
    with store.db() as db:
        rows=db.execute("""select t.target,t.done,t.error,o.id,o.output,o.intake,m.state,m.snapshot,
               m.material_id,m.receipt_id,m.sha256,m.version from targets t left join outputs o on o.target=t.id
               left join ai_youtube_final_material m on o.id=m.task_id where t.batch=? order by t.rowid,o.rowid""",
               (bid,)).fetchall()
    pairs=[]
    pending=bad=0
    for r in rows:
        if r['state']=='ready' and r['intake']=='sent':
            snap=json.loads(r['snapshot'])
            drama=snap['drama']
            target=json.loads(r['target'])
            mid=str(r['material_id'] or '')
            if (r['receipt_id'] and r['sha256'] and str(drama['product_id'])==str(product) and
                    str(snap['request']['app_id'])==str(product) and drama['product']==catalog and
                    drama['content_id']==target['content_id']==snap['request']['content_id'] and
                    drama['language']==target['language'] and mid.isdigit() and int(mid)>0
                    and mid!=target['input_id'] and json.loads(r['output'])['status']=='ready'):
                pair=[mid,drama['content_id']]
                if assignments is not None:
                    item=assignments.get(target['input_id'])
                    if not item or item['cid']!=pair[1] or item['language']!=target['language']:
                        bad+=1
                        continue
                    pair.append(recut_channels.commission(item))
                if pair not in pairs:pairs.append(pair)
            else:bad+=1
        elif not r['done'] or r['intake'] in ('pending','review') or (r['intake']=='sent' and r['state'] not in ('failed','unknown')):
            pending+=1
        else:bad+=1
    return pairs,pending,bad


def stage(store,bid,label,error=''):
    with store.db(True) as db:
        db.execute("update recut_run set stage=?,error=?,updated=? where bid=? and (stage<>? or error<>?)",
                   (label,error,time.time(),bid,label,error))


def record(store,key,state,result,channel=None,template=None):
    if channel:
        result['channel'] = channel
    if template:
        result['template'] = template
    with store.db(True) as db:
        db.execute("update recut_delivery set state=?,result=?,updated=? where op=?",
                   (state,packed(result),time.time(),key))


def recap_stage(store, bid, *, from_receipt=False):
    """A receipt for one lane must not declare the entire batch published."""
    with store.db() as db:
        if from_receipt:
            current = db.execute("select stage from recut_run where bid=?", (bid,)).fetchone()[0]
            if current in ('停止交接', '交接待重试', '制作入库中', '制作中'):
                return
        orders = deliveries(db, bid)
    states = {d['state'] for d in orders}
    if not states:
        return
    if states & {'核对中', '发布待核对'}:
        label = '发布待核对'
    elif states & {'已提交', '发布处理中'}:
        label = '发布处理中'
    elif len(states) == 1:
        label = states.pop()
    elif any(d.get('published') for d in orders):
        label = '部分发布'
    else:
        label = '无成功帖'
    errors = dict.fromkeys(d['channel'].upper() + ' #'+d.get('template','')+' · ' + d['error'] for d in orders if d.get('error'))
    stage(store, bid, label, '；'.join(errors))


def handoff(store,row):
    cfg=json.loads(row['config'])
    current=json.loads(row['current'])
    bid=row['bid']
    p=cfg['recut']
    paid=p['source']==recut_rank.PAID
    assignments={v['mid']:v for v in json.loads(row['info'])['picks']} if paid else None
    pairs,pending,bad=eligible(store,bid,assignments,product=cfg['product_id'])
    if not p.get('targets'):
        return handoff_target(store,row,cfg,current,pairs,pending,bad)
    if (not current['enabled'] and not cfg.get('recut_once')) or not romance_daily.matches(current,cfg):
        stage(store,bid,'停止交接','模板已停用或变更，未提交的成片保留在素材库')
        return
    if not pairs:
        stage(store,bid,'制作入库中' if pending else '未取得有效入库回执')
        return
    errors = []
    for target in p['targets']:
        try:
            projected=recap_board.for_target(cfg,target)
            chosen=pairs
            if paid and automation.key(target)!=automation.key(p):
                # Only the primary X profile owns channel-specific commissions.
                # Other bindings consume ordinary exact 3214 material IDs.
                projected['recut']['source']='extra'
                chosen=[q[:2] for q in pairs]
            handoff_target(store,row,projected,current,chosen,pending,bad)
        except Exception as exc:
            errors.append(automation.key(target).upper()+' · '+reason(exc))
    if errors:
        stage(store,bid,'交接待重试','；'.join(errors))
    elif pending:
        stage(store,bid,'制作入库中')
    else:
        recap_stage(store,bid)


def handoff_target(store,row,cfg,current,pairs,pending,bad):
    who,bid=row['owner'],row['bid']
    p=cfg['recut']
    platform=store.sources.cat.platform
    lane,tid=p['channel'],p['template']
    paid=p['source']==recut_rank.PAID
    immediate=cfg.get('style')!=recut_rank.STYLE
    multi = bool(p.get('targets'))
    if not lane:
        stage(store,bid,'制作中' if pending else ('入库完成' if not bad else '部分未入库'))
        return
    def previous(db):
        sql = 'select pairs from recut_delivery where bid=?'
        args = (bid,)
        if multi:
            # Earlier snapshots had at most one destination per platform.
            sql += " and json_extract(result,'$.channel')=? and coalesce(json_extract(result,'$.template'),?)=?"
            args = (bid,lane,tid,tid)
        return [q for r in db.execute(sql,args) for q in json.loads(r[0])]
    with store.db() as db:
        prior=previous(db)
    sent={q[0] for q in prior}
    ready=[q for q in pairs if q[0] not in sent]
    if paid:
        per_channel=p.get('per_channel',1)
        ready=recut_channels.unclaimed(ready,prior,per_channel)
    if not ready:
        if pending and not sent: stage(store,bid,'制作入库中')
        elif not sent: stage(store,bid,'未取得有效入库回执')
        return
    # A manual run is authorized only for its own immutable batch and version.
    once=cfg.get('recut_once') is True
    if (not current['enabled'] and not once) or not romance_daily.matches(current,cfg):
        stage(store,bid,'停止交接','模板已停用或变更，未提交的成片保留在素材库')
        return
    # Prefer one native run. A slow sibling must not hold usable outputs indefinitely.
    if not multi and not paid and not immediate and pending and time.time()-row['updated']<3600:return
    version=cfg['destination']['version']
    skipped = ''
    try:
        check(romance_daily.matches(current,cfg,p),'changed','发布目标已取消或更换，旧批次不改投',409)
        a=pub.actor_for(platform,who,lane)
        check(pub.resolve(platform,who,cfg)['version']==version,'changed','目标模板已经变更，已保留成片',409)
    except Fault as exc:
        if (not multi and not romance_daily.active(cfg)) or exc.status not in (403,404,409):
            raise
        skipped = reason(exc)
    if not skipped and paid and cfg.get('edit_mode')=='parent_v1' and lane=='x':
        try:
            if pub.register_durations(store,bid,ready)!=len(ready):
                LOG.warning('Some X durations need native media probing for batch %s',bid)
        except Exception as exc:
            LOG.warning('X duration fallback for batch %s: %s',bid,type(exc).__name__)
    prefix = {3214:'dwcut_',3642:'moborecap_'}.get(cfg['product_id'],'clipauto_')
    key=prefix+hashlib.sha256(packed([bid,lane,tid,version,ready]).encode()).hexdigest()[:48]
    with store.db(True) as db:
        live=json.loads(db.execute('select config from templates where id=?',(cfg['id'],)).fetchone()[0])
        if (not live['enabled'] and not once) or not romance_daily.matches(live,cfg):return
        if not romance_daily.matches(live,cfg,p):
            skipped = '发布目标已取消或更换，旧批次不改投'
        if immediate or multi:
            booked = {q[0] for q in previous(db)}
            if any(q[0] in booked for q in ready):
                return
        if paid:
            # Recheck in the same transaction even when the ready subset has changed.
            prior=previous(db)
            if db.execute('select info from recut_run where bid=?',(bid,)).fetchone()[0]!=row['info']:return
            if recut_channels.unclaimed(ready,prior,per_channel)!=ready:return
        # Persist the exact intent before any network call. No time-based unlock, including after a crash.
        intent = dict(channel=lane,template=tid) if multi else {}
        if skipped:
            intent['error'] = skipped
        if not db.execute("""insert or ignore into recut_delivery(op,bid,pairs,state,result,updated)
                values(?,?,?,?,?,?)""",(key,bid,packed(ready),'已跳过' if skipped else '核对中',
                                       packed(intent),time.time())).rowcount:return
    if skipped:
        if not multi:stage(store,bid,'停止交接',skipped)
        return
    channel = lane if multi else None
    try:
        result=pub.submit(platform,a,lane,tid,version,key,ready)
        record(store,key,'已提交',dict(plan=result.get('due_slot_id') or result.get('submission_id') or result.get('run_id'),
                    run=result.get('run_id') or '',published=0),channel,tid if multi else None)
        if not multi:stage(store,bid,'发布已提交')
    except Exception as exc:
        certain=getattr(exc,'status',None) in (400,401,403,404,409,422)
        record(store,key,'提交被拒' if certain else '核对中',dict(error=reason(exc)),channel,tid if multi else None)
        if not multi:stage(store,bid,'提交被拒' if certain else '发布待核对',reason(exc))


def reconcile(store,row):
    cfg=json.loads(row['config'])
    p=cfg['recut']
    channel = None
    if p.get('targets'):
        metadata=json.loads(row['result'])
        channel=metadata['channel']
        matches=[v for v in p['targets'] if v['channel']==channel and
                 v['template']==metadata.get('template',v['template'])]
        check(len(matches)==1,'receipt','发布回执的目标模板不明确',409)
        p=matches[0]
    rec=pub.receipt(p['channel'],p['template'],row['op'],json.loads(row['pairs']),row['owner'])
    if not rec:return
    state=rec.pop('state')
    final=state in ('completed','finished','published','success','partial','partial_failed','failed','canceled','cancelled','skipped','no_candidate','rejected')
    if rec['unknown'] or state=='attention_required':
        label='发布待核对'
    elif not final:
        label='发布处理中'
    elif rec['published']:
        label='部分发布' if rec['published']<rec.get('targets',0) else '已发布'
    elif state in ('failed','rejected','canceled','cancelled'):
        label='发布失败'
    else:
        label='无成功帖'
    record(store,row['op'],label,dict(rec,native=state),channel,p['template'] if channel else None)
    if channel:
        recap_stage(store,row['bid'],from_receipt=True)
    else:
        stage(store,row['bid'],label,rec.get('error',''))


def run(store,stop):
    while not stop.is_set():
        try:
            now=datetime.now(TZ)
            with store.db() as db:
                retry=db.execute("""select 1 from recut_run where day=? and stage='选材待重试' and bid is null and updated<? limit 1""",
                           (now.date().isoformat(),time.time()-600)).fetchone()
            if retry:
                with store.db(True) as db:
                    db.execute("""delete from recut_run where day=? and stage='选材待重试' and bid is null and updated<?""",
                           (now.date().isoformat(),time.time()-600))
            due(store,now)
            with store.db() as db:
                pending=db.execute("""select r.*,b.owner,b.config,t.config as current from recut_run r
                    join batches b on b.id=r.bid join templates t on r.template=t.id
                    where r.stage not in ('入库完成','停止交接')
                    and (r.stage in ('制作中','制作入库中','交接待重试') or exists (
                      select 1 from targets g where g.batch=r.bid and g.done=1
                      and g.error='母片内容需要人工核实，未交接发布'
                      and json_extract(r.info,'$.reserves') is not null) or exists (
                      select 1 from targets g join outputs o on g.id=o.target join ai_youtube_final_material m on m.task_id=o.id
                      where g.batch=r.bid and m.state='ready' and
                      (select count(distinct coalesce(json_extract(d.result,'$.channel'),'')||':'||coalesce(json_extract(d.result,'$.template'),''))
                       from recut_delivery d,json_each(d.pairs) j where d.bid=r.bid
                       and json_extract(j.value,'$[0]')=cast(m.material_id as text))
                      < coalesce(json_array_length(b.config,'$.recut.targets'),1)))""").fetchall()
                follow=db.execute("""select d.*,b.owner,b.config from recut_delivery d join batches b on b.id=d.bid
                    where d.state in ('已提交','核对中','发布处理中','发布待核对') and d.updated<=?""",(time.time()-40,)).fetchall()
            for row in pending:
                if stop.is_set():return
                try:handoff(store,row)
                except Exception as exc:stage(store,row['bid'],'交接待重试',reason(exc))
                try:
                    from .parent_reserve import refill
                    refill(store,row)
                except Exception as exc:LOG.warning('Parent replacement %s: %s',row['bid'],type(exc).__name__)
            for row in follow:
                if stop.is_set():return
                try:reconcile(store,row)
                except Exception as exc:LOG.warning('Clip receipt %s: %s',row['bid'],type(exc).__name__)
        except Exception:
            LOG.exception('Daily clip cycle')
        stop.wait(45)
