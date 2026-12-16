"""Material-first ranking over the selected channels' free 24-hour slots."""
import json
import time
import uuid
from collections import Counter, defaultdict

from .channel_pool import iso
from .global_pool import settings, ensure_plans, calendar, upcoming_slots
from .pool_history import conflict, reservations
from .pool_profiles import language, read_profiles, profile_meta
from .templates import DEFAULT_DESCRIPTION


def rank(profile, tags, load, channel):
    audiences = [a for a in profile.get('audiences',[]) if a['matchable'] and a['share_bp']]
    if tags.get('matchable'):
        for a in audiences:
            if a['key'] != tags['audience']:
                continue
            hits = [t for t in a['children'] if t['matchable'] and t['key'] in tags['themes']
                    and t['channel_share_bp']]
            if hits:
                score = sum(t['channel_share_bp'] for t in hits)
                reason = a['name']+' · '+'、'.join(t['name'] for t in hits)+' · 频道收入占比 %.2f%%' % (score/100)
                return (0,-score,load,channel),reason
    if not audiences:
        return (1,0,load,channel),'同语种 · 无画像频道优先'
    return (2,profile['revenue_cents'],load,channel),'同语种 · 历史收入较低频道补位'


def reserve(c, row, channel, template, description, slot, reason):
    tenant,ch = row['tenant'],channel['channel_id']
    request = dict(operation_id='youtube-global-'+uuid.uuid4().hex, material_id=row['material_id'],
                   channel_id=str(channel['id']),publish_at=slot,title_template=template['title_template'] or '{name}',
                   production_template=template['production_template'],
                   description_template=template['description_template'] or description,
                   comment_template=template['comment_template'],requirements=template['cover_requirements_template'],
                   cover_source='ai')
    c.execute("INSERT INTO youtube_channel_pool_slot(tenant,channel_id,at_utc,item_id) VALUES(?,?,?,?)",
              (tenant,ch,slot,row['id']))
    c.execute("""UPDATE youtube_channel_pool_item SET state='creating',slot=?,channel_id=?,channel_name=?,
                 request=?,reason='',assignment=?,claim=?,lease_until=? WHERE id=?""",
              (slot,ch,channel.get('name') or ch,json.dumps(request,ensure_ascii=False),reason,
               uuid.uuid4().hex,time.time()+300,row['id']))
    return dict(c.execute("SELECT * FROM youtube_channel_pool_item WHERE id=?",(row['id'],)).fetchone())


def recover(planner,tenant,now):
    with planner.workflow.db(True) as c:
        if not settings(c,tenant)['enabled']:
            return
        row = c.execute("""SELECT * FROM youtube_channel_pool_item WHERE tenant=? AND global_pool=1
                           AND state='creating' AND lease_until<=? ORDER BY slot LIMIT 1""",
                        (tenant,time.time())).fetchone()
        if row:
            if row['slot']<=iso(now):
                c.execute("""UPDATE youtube_channel_pool_item SET state='failed',reason='已错过预约时间',
                             claim=NULL WHERE id=?""",(row['id'],))
                c.execute("UPDATE youtube_channel_pool_slot SET reason='已错过预约时间' WHERE item_id=?",(row['id'],))
                return
            c.execute("UPDATE youtube_channel_pool_item SET claim=?,lease_until=? WHERE id=?",
                      (uuid.uuid4().hex,time.time()+300,row['id']))
            return dict(c.execute("SELECT * FROM youtube_channel_pool_item WHERE id=?",(row['id'],)).fetchone())


def candidates(c, tenant, config, now, options):
    templates = {r['channel_id']:r for r in c.execute(
        "SELECT * FROM youtube_channel_template WHERE tenant=?",(tenant,))}
    active = {ch:opts for ch,opts in options.items() if ch in config['channels'] and opts['eligible']
              and ch in templates and templates[ch]['language'] and templates[ch]['cover_requirements_template']
              and (not templates[ch]['comment_template'] or opts.get('comment_eligible'))}
    plans = calendar(c,tenant,config,now)
    slots = {ch:list(upcoming_slots(plans[ch],now)) for ch in active}
    occupied = c.execute("SELECT channel_id,at_utc FROM youtube_channel_pool_slot WHERE tenant=? AND at_utc>?",
                             (tenant,iso(now)))
    used = {(ch,at) for ch,at in occupied}
    available = {ch:[at for at in times if (ch,at) not in used] for ch,times in slots.items()}
    return active,templates,available,Counter(ch for ch,at in used)


def plan(planner,tenant):
    w,now = planner.workflow,planner.clock()
    # Recovery uses the exact frozen operation, not a fresh ranking.
    while planner.active():
        item = recover(planner,tenant,now)
        if not item:
            break
        planner.prepare((tenant,item['channel_id']),item)
    with w.db(True) as c:
        config = settings(c,tenant)
        if not config['enabled']:
            return
        ensure_plans(c,tenant,config,now)
        if not c.execute("""SELECT 1 FROM youtube_channel_pool_item WHERE tenant=? AND global_pool=1
                            AND state='pending' LIMIT 1""",(tenant,)).fetchone():
            return
    if w.channel_directory:
        directory = w.channel_directory.options()
        if directory.get('checking') or directory.get('error'):
            return
        channels = directory['channels']
    else:
        channels = w.channels({'tenant_key':tenant})
    with w.db() as c:
        c.execute('BEGIN')
        active,templates,slots,load = candidates(c,tenant,config,now,{r['channel_id']:r for r in channels})
        by_lang = defaultdict(list)
        for ch in active:
            by_lang[language(templates[ch]['language'])].append(ch)
        history = reservations(c,tenant)
        profiles = read_profiles(c,tenant)
        waiting = not profile_meta(c)
        labels = {(cid,lang):json.loads(data) for cid,lang,data in c.execute(
            "SELECT content_id,language,body FROM youtube_pool_classification")}
        desc = c.execute("SELECT description FROM youtube_auto_setting WHERE tenant=?",(tenant,)).fetchone()
        description = (desc[0] if desc else '') or DEFAULT_DESCRIPTION
        queue = c.execute("""SELECT id,tenant,material_id,content_id,app_id,language,reason,pin_order
                             FROM youtube_channel_pool_item WHERE tenant=? AND global_pool=1 AND state='pending'
                             ORDER BY pin_order DESC,position,id""",(tenant,)).fetchall()
    reasons = []
    for row in queue:
        if not planner.active():
            return
        lang,cid,mid = language(row['language']),row['content_id'],row['material_id']
        choices = by_lang[lang]
        free = [ch for ch in choices if not conflict(history[ch],cid,mid)]
        eligible = [ch for ch in free if slots[ch]]
        tags = labels.get((cid,lang)) if row['app_id']=='1479' else {}
        if not eligible:
            if not lang:
                reason = '素材缺少语种，请补齐后重新入池'
            elif not choices:
                reason = '没有同语种可用频道，请检查选择、模板和授权'
            elif not free:
                reason = '同语种频道均已发布或已安排该剧'
            else:
                reason = ''  # available on the next rolling window
            if reason!=row['reason']:
                reasons.append((reason,row['id']))
            continue
        if waiting or tags is None:
            reasons.append(('等待首份频道收入画像' if waiting else '等待更新剧目标签',row['id']))
            continue
        if row['pin_order']:
            # Among eligible channels take the first free time, then use the usual profile ranking.
            earliest = min(slots[ch][0] for ch in eligible)
            eligible = [ch for ch in eligible if slots[ch][0] == earliest]
        ch = min(eligible, key=lambda k: rank(profiles.get(k,{}),tags or {},load[k],k)[0])
        _,reason = rank(profiles.get(ch,{}),tags or {},load[ch],ch)
        slot = slots[ch][0]
        with w.db(True) as c:
            latest = settings(c,tenant)
            if not latest['enabled'] or config['version'] != latest['version']:
                return
            if not c.execute("SELECT 1 FROM youtube_channel_pool_item WHERE id=? AND state='pending'",
                             (row['id'],)).fetchone():
                continue
            fresh = c.execute("SELECT version FROM youtube_channel_template WHERE tenant=? AND channel_id=?",
                              (tenant,ch)).fetchone()
            if not fresh or fresh[0]!=templates[ch]['version'] or slot<=iso(planner.clock()):
                return
            if c.execute("SELECT 1 FROM youtube_channel_pool_slot WHERE tenant=? AND channel_id=? AND at_utc=?",
                         (tenant,ch,slot)).fetchone():
                return
            # Recheck the authoritative rows under the write lock. A channel import
            # or another worker may have reserved the drama while we were scoring.
            if conflict(reservations(c,tenant,ch)[ch],cid,mid):
                history[ch][('content',cid)] = 'busy'
                continue
            item = reserve(c,row,active[ch],templates[ch],description,slot,reason)
        if planner.prepare((tenant,ch),item):
            slots[ch].pop(0)
            history[ch][('content',cid)] = 'busy'
            load[ch] += 1
        else:
            slots[ch].clear()
    if reasons:
        with w.db(True) as c:
            if settings(c,tenant)['version']==config['version']:
                c.executemany("UPDATE youtube_channel_pool_item SET reason=? WHERE id=? AND state='pending'",reasons)


def failure(c,item,code,message,transient):
    if transient:
        c.execute("""UPDATE youtube_channel_pool_item SET reason=?,lease_until=?,claim=NULL WHERE id=?""",
                  (message,time.time()+60,item['id']))
        return
    c.execute("DELETE FROM youtube_channel_pool_slot WHERE item_id=?",(item['id'],))
    if code in ('history_changed','channel_unavailable','channel_identity_changed','comment_scope_required',
                'feature_disabled','material_source_unconfigured','publish_at_past'):
        c.execute("""UPDATE youtube_channel_pool_item SET channel_id='',channel_name='',state='pending',slot=NULL,
                     claim=NULL,lease_until=0,request=NULL,assignment='',reason=? WHERE id=?""",(message,item['id']))
    else:
        c.execute("""UPDATE youtube_channel_pool_item SET state='failed',slot=NULL,claim=NULL,lease_until=0,
                     request=NULL,reason=? WHERE id=?""",(message,item['id']))
