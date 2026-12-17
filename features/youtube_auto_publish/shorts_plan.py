"""Select once per slot. Recheck under the write lock before reserving any code."""
import re
import heapq
import sqlite3
from datetime import datetime, timedelta, timezone

from . import shorts_store as db
from .channel_pool import iso, utc, MID
from .pool_profiles import read_profiles, language
from .scheduling import normalize_publish_at
from .templates import WorkflowError


def options(data, cfg):
    mode = data.get('mode','template')
    if cfg['model']=='pool' and mode in ('template','pool'):
        mode = 'profile_pool'
    db.check(mode in ('template','material','drama','pool','serial') or
             (mode=='profile_pool' and cfg['model']=='pool'), '发布模式无效')
    subset = db.ids(data.get('channel_ids') or cfg['channel_ids'])
    db.check(set(subset) <= set(cfg['channel_ids']), '所选频道不属于这个模板')
    opt = dict(mode=mode, channel_ids=subset, publish_at=normalize_publish_at(data.get('publish_at')))
    key = re.compile('[A-Za-z0-9_-]{1,64}')
    if mode == 'material':
        opt['material_id'] = db.ids([data.get('material_id','')])[0]
    if mode == 'drama':
        for field in ('content_ids','resource_ids'):
            if data.get(field):
                opt[field] = db.ids(data[field],pattern=key)
        db.check(opt.get('content_ids') or opt.get('resource_ids'),'请指定剧目或资源 ID')
    if mode == 'serial':
        opt['content_id'] = db.ids([data.get('content_id','')],pattern=key)[0]
        opt['material_ids'] = db.ids(data.get('material_ids'),500)
    return opt


def history(c):
    used, cool, busy = set(), {}, set()
    for r in c.execute("""SELECT material_id,content_id,channel_id,scheduled_at,created_at FROM youtube_shorts_job WHERE state<>'cancelled'"""):
        used.add(r['material_id'])
        key = (r['channel_id'],r['content_id'])
        cool[key] = max(cool.get(key,''), r['scheduled_at'] or r['created_at'])
        if r['scheduled_at']:
            busy.add((r['channel_id'],r['scheduled_at']))
    for mid,ch,cid,stamp in c.execute('SELECT material_id,channel_id,content_id,published_at FROM youtube_shorts_prior'):
        used.add(mid)
        cool[ch,cid] = max(cool.get((ch,cid),''),stamp)
    busy.update((a,b) for a,b in c.execute('SELECT channel_id,at_utc FROM youtube_channel_pool_slot WHERE at_utc>?',(iso(utc()),)))
    return used,cool,busy


def cooling(cool,ch,content,when,days):
    cutoff = datetime.fromisoformat(when.replace('Z','+00:00')) - timedelta(days=days)
    return days and cool.get((ch,content),'') > iso(cutoff)


def source_for(w, actor):
    from .shorts_source import ShortSource
    return ShortSource(w.source.query_runner,actor=actor)


def schedule(candidate, planned, now):
    start = candidate.get('deploy_time')
    if start:
        if isinstance(start,datetime):
            start = iso(start)
        elif str(start).isdigit():
            start = iso(datetime.fromtimestamp(int(start),timezone.utc))
        else:
            start = normalize_publish_at(str(start))
        if start > iso(now):
            return max(planned,start)
    return planned


def public(row,cfg):
    out = {k:v for k,v in row.items() if k not in ('candidate','local_id','source_url')}
    meta = row.get('candidate') or {}
    out.update({k:meta.get(k,'') for k in ('material_name','drama_name','source_duration_seconds','drama_metrics','material_metrics','profile_score')})
    if meta:
        from .shorts_copy import texts
        out.update(texts(cfg,'DEMO',{'macro_name':meta.get('drama_name') or '', 'macro_desc':meta.get('description') or ''},preview=True,language=row.get('language')))
        out['code']='DEMO'
    return out


def _pool_assignment(queues, skipped):
    """Give a contested clip to the strongest match. Other channels advance
    lazily to the next eligible clip without changing the pool or the ledger.
    """
    heap, taken, assigned = [], set(), {}
    def advance(index):
        row, stream = queues[index]
        reason = '素材池没有符合语种、筛选、冷却、排重和画幅要求的可用素材'
        try:
            for pick in stream:
                if pick['material_id'] not in taken:
                    heapq.heappush(heap, (-(pick['candidate'].get('profile_score') or 0), index, pick))
                    return
        except WorkflowError as exc:
            if exc.status >= 500:
                raise
            reason = str(exc)
        skipped.append(dict(row,status='skipped',reason=reason))
    for index in range(len(queues)):
        advance(index)
    while heap:
        _,index,pick = heapq.heappop(heap)
        if pick['material_id'] in taken:
            advance(index)
        else:
            taken.add(pick['material_id'])
            assigned[index] = pick
    return [assigned[i] for i in sorted(assigned)]


def select(w, actor, t, opt, src, now):
    cfg = t['config']
    listing = w.channel_list(actor)
    db.check(not listing.get('checking') and not listing.get('error'), '频道授权正在刷新，请稍后重试','channels_busy',503)
    channels = {str(v['id']):v for v in listing['channels']}
    with w.db() as c:
        used,cool,busy = history(c)
        profiles = read_profiles(c, t['tenant'])
        if opt['mode'] in ('pool','profile_pool'):
            mids = [mid for mid, in c.execute('SELECT material_id FROM youtube_shorts_inventory WHERE template_id=? ORDER BY rowid',(t['id'],)) if mid not in used]
            db.check(mids or opt['mode']=='profile_pool','模板库存中没有可分配的素材')
            opt = dict(opt,material_ids=mids)
        active = {r[0] for r in c.execute('SELECT content_id FROM youtube_shorts_series WHERE tenant=? AND active=1',(t['tenant'],))}
        if opt['mode']=='serial':
            db.check(opt['content_id'] not in active,'本剧已有连载，请等待后续排期')
            if cfg['model']=='pool':
                inventory = {mid for mid, in c.execute('SELECT material_id FROM youtube_shorts_inventory WHERE template_id=?',(t['id'],))}
                db.check(set(opt['material_ids']) <= inventory,'请先将连载素材全部加入本模板素材池')
    wanted = opt['channel_ids']
    serial = opt['mode']=='serial'
    rows,skipped,choices = [],[],[]
    profile_pool = opt['mode']=='profile_pool'
    restricted = set(opt['material_ids']) if opt['mode'] in ('pool','serial','profile_pool') else None
    queues = []

    def matches(row):
        real, lang, at = row['channel_id'],row['language'],row['scheduled_at']
        for candidate in src.candidates(cfg,lang,opt,profile=profiles.get(real) or {},now=now):
            mid,cid = str(candidate['material_id']),str(candidate['content_id'])
            if cid in active or mid in used or not MID.fullmatch(mid) or not re.fullmatch('[a-zA-Z0-9_-]{10,32}',cid):
                continue
            if opt['mode']=='material' and mid != opt['material_id']:
                continue
            if restricted is not None and mid not in restricted:
                continue
            if serial and opt['content_id']!=cid:
                continue
            slot = schedule(candidate,at,now)
            if profile_pool and slot != at:
                continue  # A later release date cannot move a pool slot.
            if slot and (real,slot) in busy:
                continue
            if not serial and cooling(cool,real,cid,slot or iso(now),cfg['cooldown_days']):
                continue
            if not src.portrait(candidate):
                continue
            safe = {k:str(candidate.get(k,'') or '') for k in ('material_name','drama_name','source_duration_seconds','source_url','description')}
            safe.update({key:candidate.get(key) for key in ('drama_metrics','material_metrics','profile_score')})
            safe['not_before'] = schedule(candidate,'',now)
            yield dict(row,candidate=safe,content_id=cid,material_id=mid,
                              scheduled_at=slot,status='pending',reason='')

    for local in wanted:
        ch = channels.get(local) or {}
        real = cfg['channel_map'].get(local)
        lang = language(ch.get('language'))
        at = opt['publish_at']
        row = dict(channel_id=real,channel_name=ch.get('name') or real,local_id=local,language=lang,scheduled_at=at)
        reason = ''
        if not ch or real != ch['channel_id']:
            reason = '频道已移除或授权身份已变化'
        elif not ch.get('eligible'):
            reason = ch.get('reason') or '频道暂不可用'
        elif not lang:
            reason = '请先设置频道语种'
        elif at and (real,at) in busy:
            reason = '频道此时段已有任务'
        elif cfg['cover_mode']=='review' and not w.channel_templates.get(t['tenant'],real).get('cover_requirements_template'):
            reason = 'AI 审核模式需要先在频道模板填写封面要求'
        elif profile_pool and not restricted:
            reason = '素材池为空或素材均已使用，请补充素材'
        if reason:
            skipped.append(dict(row,status='skipped',reason=reason))
            continue
        if profile_pool:
            queues.append((row,matches(row)))
            continue
        found = []
        try:
            stream = matches(row)
            if serial:
                found = list(stream)
            else:
                first = next(stream,None)
                if first:
                    found.append(first)
        except WorkflowError as ex:
            if ex.status >= 500:
                raise
            reason = str(ex)
        if serial:
            mapping = {r['material_id']:r for r in found}
            if set(mapping) != set(opt['material_ids']):
                found = []
                reason = '集序中有不符合语种、剧目、画幅或排重条件的素材'
            else:
                found = [mapping[mid] for mid in opt['material_ids']]
                for episode,r in enumerate(found,1):
                    r['episode'] = episode
                    if episode>1:
                        r.update(status='reserved',scheduled_at='',reason='等待上一集公开及后续排期')
        if not found:
            skipped.append(dict(row,status='skipped',reason=reason or '无符合筛选、冷却、排重及画幅条件的素材'))
            continue
        if serial or opt['mode']=='material':
            choices.append(found)
            if cfg['model'] not in ('income','pool'):
                break
        else:
            for pick in found:
                used.add(pick['material_id'])
            rows.extend(found)
    if profile_pool:
        rows = _pool_assignment(queues, skipped)
    if choices:
        rows = max(choices,key=lambda batch:batch[0]['candidate'].get('profile_score') or 0)
    return rows,skipped


def execute(w,actor,tid,data,*,commit=False,automatic=False,source=None,now=None,trigger_at=''):
    now = now or utc()
    tenant,owner = w._actor(actor)
    op = data.get('operation_id','')
    version = data.get('version',-1)
    if commit:
        db.check(isinstance(op,str) and re.fullmatch('[a-zA-Z0-9_-]{8,128}',op),'请提供本次操作标识')
    digest = db.sha([str(tid),data])
    with w.db() as c:
        if commit:
            prior = c.execute('SELECT id,digest FROM youtube_shorts_run WHERE tenant=? AND owner=? AND operation_id=?',
                              (tenant,owner,op)).fetchone()
            if prior:
                db.check(prior['digest']==digest,'本次操作已使用其他参数提交','operation_conflict',409)
                return db.runs(w,actor,prior['id'])
        t = db.template(w,c,actor,tid,version)
    cfg = t['config']
    opt = options(data,cfg)
    # A due pool slot owns the clock, but the uploader must receive an immediate
    # request, never a YouTube schedule whose release time has already passed.
    if automatic and cfg['model']=='pool':
        db.check(opt['mode']=='profile_pool' and not opt['publish_at'] and trigger_at
                 and normalize_publish_at(trigger_at)==trigger_at and trigger_at<=iso(now),
                 '素材池定时任务需要有效的触发时间')
    else:
        db.check(not trigger_at,'此模式不支持定时触发')
    normalize_publish_at(opt['publish_at'],future=True)
    picks,skip = select(w,actor,t,opt,source or source_for(w,actor),now)
    # Metrics may refresh between clicks. Verify selected identities/order, source URLs and slots.
    facts = [dict(r,candidate=r['candidate']['source_url']) for r in picks]
    proof = db.sha([t['id'],version,opt,facts,skip])
    if not commit:
        return dict(template_id=t['id'],template_name=t['name'],mode=opt['mode'],preview_hash=proof,
                    rows=[public(r,cfg) for r in picks+skip],total=len(picks)+len(skip),skipped=len(skip))
    db.check(automatic or data.get('preview_hash') == proof,'预演后候选、排期或规则已变化，请重新预演','preview_changed',409)
    db.check(automatic or picks, '没有可执行的素材')
    stamp = iso(now)
    for pick in picks:
        normalize_publish_at(pick['scheduled_at'],future=True)
    try:
        with w.db(True) as c:
            current = db.template(w,c,actor,tid,version)
            db.check(not automatic or current['enabled'],'模板已暂停')
            used,cool,busy = history(c)
            run = c.execute("""INSERT INTO youtube_shorts_run(tenant,owner,template_id,template_name,version,
                config,mode,created_at,operation_id,digest,skipped) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                (tenant,owner,tid,t['name'],version,db.dump(cfg),opt['mode'],stamp,op,digest,db.dump(skip))).lastrowid
            series = None
            if opt['mode']=='serial':
                series = c.execute('INSERT INTO youtube_shorts_series(tenant,template_id,channel_id,content_id) VALUES(?,?,?,?)',
                    (tenant,tid,picks[0]['channel_id'],opt['content_id'])).lastrowid
            blocked = {cid for cid, in c.execute('SELECT content_id FROM youtube_shorts_series WHERE tenant=? AND active=1',(tenant,))}
            for r in picks:
                mid,ch,at = r['material_id'],r['channel_id'],r['scheduled_at']
                from .channel_removal import require_listed
                require_listed(c,tenant,ch)
                if opt['mode'] in ('profile_pool','pool') or (cfg['model']=='pool' and opt['mode']=='serial'):
                    db.check(c.execute('SELECT 1 FROM youtube_shorts_inventory WHERE template_id=? AND material_id=?',
                                       (tid,mid)).fetchone(),'素材已移出本模板的素材池','preview_changed',409)
                if trigger_at:
                    r['candidate']['pool_trigger_at'] = trigger_at
                db.check(mid not in used and (ch,at) not in busy and (series or r['content_id'] not in blocked) and
                         (series or not cooling(cool,ch,r['content_id'],at or stamp,cfg['cooldown_days'])),
                         '素材或时段已被占用，请重新预演','preview_changed',409)
                task_id = db.sha(['youtube-auto-preparation-v1',tenant,owner,'yt-shorts-'+db.sha([run,mid])])[:32]
                job = dict(r,task_id=task_id,created_at=stamp)
                c.execute("""INSERT INTO youtube_shorts_job(task_id,material_id,content_id,channel_id,channel_name,local_id,
                           language,run_id,candidate,scheduled_at,created_at,state,series,episode)
                           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                          (task_id,mid,r['content_id'],ch,r['channel_name'],r['local_id'],r['language'],run,
                           db.dump(r['candidate']),at,stamp,'waiting' if r['status']=='reserved' else 'pending',series,r.get('episode')))
                db.allocate(c,job,tid)
                if trigger_at or at:
                    db.reserve_time(c,tenant,ch,trigger_at or at)
            if automatic:
                c.executemany('INSERT INTO youtube_shorts_slot VALUES(?,?,?,?)',
                              [(tid,k,trigger_at or opt['publish_at'],run) for k in opt['channel_ids']])
            notice = '已提交 '+str(len(picks))+' 条' if picks else '此排期无匹配素材'
            if opt['mode']=='profile_pool':
                notice = f'素材池已选 {len(picks)} 条，跳过 {len(skip)} 个频道'
                if not picks and skip:
                    notice += ' · ' + skip[0]['reason'][:110]
            c.execute('UPDATE youtube_shorts_template SET notice=? WHERE id=?',
                      (notice,tid))
    except sqlite3.IntegrityError:
        with w.db() as c:
            prior = c.execute('SELECT id,digest FROM youtube_shorts_run WHERE tenant=? AND owner=? AND operation_id=?',
                              (tenant,owner,op)).fetchone()
        if prior and prior['digest']==digest:
            return db.runs(w,actor,prior['id'])
        raise WorkflowError('reservation_conflict','素材、连载或排期已被占用，请重新预演',409) from None
    return db.runs(w,actor,run)
