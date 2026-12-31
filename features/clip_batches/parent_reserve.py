"""Replace failed parents without changing already submitted assignments."""
from collections import Counter
from datetime import date
import json
import time

from ai_video_editing.runtime import check, packed, owner
from . import recut_channels as channels, recut_publish as pub
from .store import ident

REJECTED = "母片内容需要人工核实，未交接发布"


def freeze(data, cooling, generated, omitted):
    """Retain the matching graph from the same metrics and portrait snapshot."""
    pool = [v for v in data['candidates'] if v['mid'] not in generated and v['mid'] not in omitted
            and v['mid'] not in cooling['mid'] and (v['language'], v['rid']) not in cooling['rid']]
    return dict(candidates=pool, channels=data['channels'], capacity=data['capacity'])


def replacements(info, failed, sealed, unavailable, max_materials=None):
    pool = info['reserves']
    active = {p['mid']:p for p in info['picks']}
    missing = Counter(a for m in failed for a in active[m]['accounts'])
    available = {p['mid']:0 for p in info.get('rejected',[])}
    for mid, item in active.items():
        available[mid] = (0 if mid in failed or mid in sealed else pool['capacity']-len(item['accounts']))
    targets = []
    for a in pool['channels']:
        if a['id'] not in missing:
            continue
        # A planned video may fill a spare slot only if its existing time
        # limit also works for the additional channel.
        targets.append(dict(a,options=[mid for mid in a['options']
                            if mid not in active or active[mid]['maximum'] <= a['maximum']]))
    data = dict(pool,channels=targets,available=available)
    existing={(a,mid) for mid,v in active.items() for a in v['accounts']}
    return channels.allocate(data,dict(mid=set(),rid=set()),set(),unavailable,
          per_channel=info.get('per_channel',1),needs=missing,exclude=existing,
          max_materials=max_materials, existing=active.keys() - failed.keys())


def refill(store, row):
    cfg = json.loads(row['config'])
    if cfg.get('edit_mode') != 'parent_v1':
        return False
    bid = row['bid']
    with store.db() as db:
        blocked = db.execute("""SELECT id,target FROM targets t WHERE t.batch=? AND t.done=1 AND t.error=?
            AND NOT EXISTS (SELECT 1 FROM outputs o WHERE o.target=t.id)""",(bid,REJECTED)).fetchall()
        if not blocked:
            return False
        prior = [q for r in db.execute("SELECT pairs FROM recut_delivery WHERE bid=?",(bid,)) for q in json.loads(r[0]) if len(q)==3]
    info = json.loads(row['info'])
    current = json.loads(row['current'])
    if (not info.get('reserves') or current['version']!=cfg['version'] or
            not (current['enabled'] or cfg.get('recut_once'))):
        return False
    live = {p['mid']:p for p in info['picks']}
    failed = {json.loads(t['target'])['input_id']:t for t in blocked}
    sealed = {item['mid'] for _,_,item in prior}
    taken = {(a,item['mid']) for _,_,item in prior for a in item['accounts']}
    check(failed.keys() <= live.keys() and not sealed.intersection(failed),
          'parent','母片与交接记录不符，请核对',409)
    actor = pub.public_actor(pub.actor_for(store.sources.cat.platform,row['owner'],'x'))
    check(owner(actor)==row['owner'], 'owner', '批次归属不符',403)
    store.sources.product(actor,cfg['product_id'])
    unavailable = set(info['skipped'])
    # A later round can select one of this round's frozen alternates while
    # the first cut is in review. Keep its rank, but honor current cooldowns.
    from .recut import history
    cooling, generated = history(store,row['owner'],cfg,date.fromisoformat(info['day']),exclude=bid)
    unavailable.update(v['mid'] for v in info['reserves']['candidates'] if v['mid'] not in live
                       and (v['mid'] in generated or v['mid'] in cooling['mid']
                            or (v['language'],v['rid']) in cooling['rid']))
    while True:
        nxt = replacements(info, failed, sealed, unavailable, cfg.get('max_materials'))
        additions = [p for p in nxt['picks'] if p['mid'] not in live]
        valid = {}
        if additions:
            preview = store.sources.preview(cfg,'material',[dict(id=p['mid'],count=1) for p in additions],actor=actor)
            valid = {(v['id'],v['content_id'],v['language']):v for v in preview
                     if not v.get('error') and v.get('count')==1}
            omitted = {p['mid'] for p in additions if (p['mid'],p['cid'],p['language']) not in valid}
            if omitted:
                unavailable.update(omitted)
                continue
        break
    for mid in failed:
        info.setdefault('rejected',[]).append(dict(live.pop(mid),reason=REJECTED))
    for item in nxt['picks']:
        if item['mid'] in live:
            live[item['mid']]['accounts'].extend(item['accounts'])
        else:
            item['edit_mode']='parent_v1'
            live[item['mid']]=item
    limit=info.get('per_channel',1)
    assignments=[(a,m) for m,item in live.items() for a in item['accounts']]
    counts=Counter(a for a,m in assignments)
    check(len(set(assignments))==len(assignments) and taken.issubset(assignments)
          and all(n<=limit for n in counts.values())
          and all(len(p['accounts'])<=info['capacity'] for p in live.values()),
          'parent','顺延后频道重复或超过成片上限',409)
    remap={a['id']:a for a in nxt['channels']}
    for a in info['channels']:
        replacement=remap.get(a['id'])
        if replacement:
            kept=[v for v in channels.channel_picks(a) if v['mid'] not in failed]
            channels.set_picks(a,kept+channels.channel_picks(replacement),limit,replacement['reason'])
    info.update(picks=sorted(live.values(),key=channels.order),skipped=sorted(unavailable))
    channels.summarize(info)
    check(set(assignments)=={(a['id'],v['mid']) for a in info['channels'] for v in channels.channel_picks(a)},
          'parent','顺延后频道与素材不一致',409)
    with store.db(True) as db:
        fresh = db.execute("""SELECT r.info,t.config,r.stage FROM recut_run r JOIN templates t ON t.id=r.template
                               WHERE r.bid=?""",(bid,)).fetchone()
        if (not fresh or fresh['info']!=row['info'] or fresh['stage']=='停止交接'
            or json.loads(fresh['config'])['version']!=cfg['version']
            or any(len(q)==3 and q[2]['mid'] in {p['mid'] for p in nxt['picks']}
                   for r in db.execute("SELECT pairs FROM recut_delivery WHERE bid=?",(bid,))
                   for q in json.loads(r[0]))):
            return False
        for t in blocked:
            target=dict(json.loads(t['target']),count=0,excluded=REJECTED)
            changed=db.execute("""UPDATE targets SET target=?,stage='原片未通过检查 · 已顺延选材',
                failures=0,error='' WHERE id=? AND done=1 AND error=? AND NOT EXISTS
                (SELECT 1 FROM outputs WHERE target=targets.id)""",(packed(target),t['id'],REJECTED))
            check(changed.rowcount,'parent','原片状态已变更，需重新核对',409)
        for item in additions:
            v=valid[item['mid'],item['cid'],item['language']]
            target=dict(v,id=ident('t_'),input_id=item['mid'],key=v['source_key'],
                        count=1,channel_max_seconds=item['maximum'])
            db.execute('INSERT INTO targets(id,batch,target) VALUES(?,?,?)',(target['id'],bid,packed(target)))
        db.execute("UPDATE recut_run SET info=?,stage='制作中',updated=? WHERE bid=?",
                   (packed(info),time.time(),bid))
    return True
