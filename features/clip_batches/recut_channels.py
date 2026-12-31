"""Match distinct paid creatives per X channel and follow their 3214 receipts."""
from collections import Counter, defaultdict, deque
from decimal import Decimal
import json
import logging
import os
from pathlib import Path
import subprocess
import sys

from ai_video_editing.runtime import check, packed
from . import recut_schedule


def inputs(cfg, who, day):
    # Use only the X owner's read credentials and its own Python modules. The clip
    # worker never imports the publisher bootstrap or opens a writable X store.
    pid = subprocess.check_output(['systemctl','show','x-tag-auto','-p','MainPID','--value'],
                                  text=True, timeout=8).strip()
    check(pid.isdigit() and int(pid)>0, 'publisher','X 画像服务暂不可用',503)
    process = Path('/proc') / pid
    root = (process/'cwd').resolve(strict=True)
    env = dict(PATH=os.defpath,LANG='C.UTF-8',PYTHONPATH=str(root))
    keys = {'X_POST_AUTOMATION_INTERNAL_URL','X_AUTO_POST_INTERNAL_TOKEN','X_POST_AUTO_INTERNAL_TOKEN',
            'X_AUTO_POST_DB_PATH','X_AUTO_POST_BLACKLIST_DATABASE'}
    for kv in (process/'environ').read_bytes().decode('utf8','ignore').split(chr(0)):
        key, _, value = kv.partition('=')
        if key in keys or key.startswith('X_AUTO_POST_MYSQL_'):
            env[key] = value
    dest = cfg['destination']
    args = dict(day=day.isoformat(),tenant=json.loads(who)[0],template=cfg['recut']['template'],
                version=dest['version'],min_seconds=(0 if cfg.get('edit_mode')=='parent_v1' else
                    max(cfg['min_seconds'],int(dest.get('minimum') or 0))),
                counters='/mnt/data-disk/social-material-effects/x.sqlite3')
    try:
        job = subprocess.run([sys.executable,'-B',str(Path(__file__).with_name('recut_paid.py'))],
                cwd=root, env=env, input=packed(args), text=True, capture_output=True, timeout=145)
    except subprocess.TimeoutExpired:
        check(False,'snapshot','读取投放数据或频道画像超时，请稍后重试',503)
    if job.returncode:
        logging.warning('Paid clip selection failed: %s',job.stderr.splitlines()[-1].split(':')[0][:60]
                        if job.stderr else job.returncode)
        check(False,'snapshot','投放或频道数据暂不可用，请稍后重试',503)
    result = json.loads(job.stdout)
    check(not result.get('error'),'snapshot',result.get('error'),503)
    return result


def order(v):
    return (-Decimal(v['revenue']), v['views'] is None, -(v['views'] or 0), int(v['mid']))


def channel_picks(channel):
    if 'selections' in channel:
        return channel['selections']
    return [dict(mid=channel['mid'],rank=channel.get('rank'))] if channel.get('mid') else []


def set_picks(channel, values, wanted, missing=''):
    values=sorted(values, key=lambda v: v['rank'])
    channel['selections']=values
    channel.pop('mid',None)
    channel.pop('rank',None)
    if values:
        channel.update(values[0])  # Existing single-pick consumers.
    channel['reason']='' if len(values)>=wanted else (
        missing or channel.get('reason') or '合格素材或剩余频道名额不足')


def summarize(info):
    sizes=[len(channel_picks(a)) for a in info['channels']]
    limit=info.get('per_channel',1)
    info.update(matched=sum(bool(n) for n in sizes), placements=sum(sizes),
                filled=sum(n==limit for n in sizes),requested=limit*len(sizes),
                reasons=dict(Counter(a['reason'] for a in info['channels'] if a['reason'])))
    return info


def allocate(data, cooling, generated, unavailable=(), *, per_channel=1, needs=None, exclude=None,
             max_materials=None, existing=()):
    """Add slots in revenue order. Augment through earlier slots only to increase coverage."""
    channels = {a['id']:dict(a) for a in data['channels']}
    rows = {}
    resources, dramas = set(), set()
    for v in sorted(data['candidates'],key=order):
        mid, lang = v['mid'], v['language']
        if (mid in generated or mid in cooling['mid'] or (lang,v['rid']) in cooling['rid']
                or mid in unavailable):
            continue
        # Keep one selected parent per language and resource.
        if (lang,v['rid']) in resources or (lang,v['cid']) in dramas:
            continue
        rows[mid] = dict(v,accounts=[])
        resources.add((lang,v['rid']))
        dramas.add((lang,v['cid']))
    edges = defaultdict(list)
    choices, demand, remaining = {}, {}, {}
    for aid,a in channels.items():
        options = set(a.pop('options'))
        choices[aid] = [m for m in rows if m in options]
        demand[aid] = per_channel if needs is None else needs[aid]
        for mid in choices[aid]:
            if not exclude or (aid,mid) not in exclude:
                edges[mid].append(aid)
        if not choices[aid] and not a['reason']:
            a['reason'] = '原剧不可用' if options.intersection(unavailable) else '母素材或同剧冷却'
    priority={mid:i for i,mid in enumerate(rows)}
    assigned = {aid:set() for aid in channels}
    limits=Counter()
    for mid in rows:
        edges[mid].sort(key=lambda aid:len(choices[aid]))
        remaining[mid]=min(data.get('available',{}).get(mid,data['capacity']),len(edges[mid]))
        if remaining[mid]:
            limits.update(edges[mid])
    def augment(root,level):
        queue, parent, visited = deque([root]), {root:None}, set()
        while queue:
            mid = queue.popleft()
            for aid in edges[mid]:
                if aid in visited or mid in assigned[aid]:
                    continue
                visited.add(aid)
                if len(assigned[aid]) < min(level,demand[aid]):
                    while True:
                        assigned[aid].add(mid)
                        if mid == root:
                            return True
                        old = mid
                        mid, aid = parent[mid]
                        assigned[aid].remove(old)
                # Exchange the lowest-ranked existing assignment first.
                for prev in sorted(assigned[aid],key=priority.get,reverse=True):
                    if prev not in parent:
                        parent[prev]=(mid,aid)
                        queue.append(prev)
        return False

    # Give every eligible channel a first choice before filling later places.
    # There is at most one edge per (account, mother), even across rounds.
    possible={a:min(demand[a],limits[a]) for a in channels}
    # Only an augmenting path's root adds a cut. Moving assignments and
    # giving the same cut to another channel consume no additional slots.
    selected = set(existing)
    candidates = rows
    for level in range(1, max(possible.values(),default=0)+1):
        need=sum(max(0,min(level,possible[a])-len(assigned[a])) for a in channels)
        for mid in candidates:
            if not need:
                break
            if max_materials and len(selected) >= max_materials and mid not in selected:
                continue
            while remaining[mid] and need and augment(mid,level):
                selected.add(mid)
                remaining[mid]-=1
                need-=1
        if max_materials and len(selected) >= max_materials:
            candidates = [m for m in candidates if m in selected and remaining[m]]
            if not candidates:
                break
    for aid,a in channels.items():
        values=[dict(mid=m,rank=i) for i,m in enumerate(choices[aid],1) if m in assigned[aid]]
        for v in values:
            rows[v['mid']]['accounts'].append(aid)
        if not values and not a['reason']:
            a['reason']='符合条件的成片已达频道上限'
        limited = max_materials and len(selected) >= max_materials and any(
            m not in selected and remaining[m] for m in choices[aid])
        set_picks(a,values,demand[aid], '已达单次剪辑素材上限' if limited else '')
    picks = [v for v in rows.values() if v['accounts']]
    for v in picks:
        v['maximum'] = min(channels[aid]['maximum'] for aid in v['accounts'])
    return summarize(dict({k:v for k,v in data.items() if k not in ('channels','candidates','available')},
                          picks=picks,channels=list(channels.values()),per_channel=per_channel))


def plan(cfg,who,day,cooling,generated):
    data=inputs(cfg,who,day)
    data['catalog_count']=len({r['mid'] for r in data['candidates']})
    data['matched_materials']=len({m for a in data['channels'] for m in a['options']})
    return allocate(data,cooling,generated,per_channel=cfg['recut'].get('per_channel',1),
                    max_materials=cfg.get('max_materials'))


def start(store,actor,who,cfg,day,cooling,generated,*,manual=False,supersedes=None,slot=1,scheduled_at=''):
    data = inputs(cfg,who,day)
    data['catalog_count'] = len({r['mid'] for r in data['candidates']})
    data['matched_materials'] = len({m for a in data['channels'] for m in a['options']})
    if manual:
        data['manual'] = True
    omitted = set()
    while True:
        info = allocate(data,cooling,generated,omitted,per_channel=cfg['recut'].get('per_channel',1),
                        max_materials=cfg.get('max_materials'))
        info.update(day=day.isoformat(),skipped=sorted(omitted),slot=slot,scheduled_at=scheduled_at)
        if cfg['recut'].get('targets'):
            info['primary']=cfg['recut']['template']
        if cfg.get('edit_mode')=='parent_v1':
            info['edit_mode']='parent_v1'
            for pick in info['picks']:
                pick['edit_mode']='parent_v1'
        if supersedes:
            info['supersedes']=supersedes
        if not info['picks']:
            recut_schedule.no_batch(store,cfg,info,'无合格素材',
                                    '、'.join(f'{k} {n}' for k,n in info['reasons'].items()))
            return
        draft = store.preview(actor,dict(template_id=cfg['id'],version=cfg['version'],kind='material',
                                rows=[dict(id=v['mid'],count=1) for v in info['picks']]),scheduled=True,manual_recut=manual)
        valid = {(str(t['id']),t['content_id'],t['language']):t['key'] for t in draft['items']
                 if not t.get('error') and t.get('count')==1}
        items = []
        for v in info['picks']:
            key = valid.get((v['mid'],v['cid'],v['language']))
            if key:
                items.append(dict(key=key,count=1))
            else:
                omitted.update(other['mid'] for other in data['candidates']
                               if other['cid']==v['cid'] and other['language']==v['language'])
        if len(items)==len(info['picks']):
            if info.get('edit_mode')=='parent_v1':
                from .parent_reserve import freeze
                info['reserves']=freeze(data,cooling,generated,omitted)
            op=recut_schedule.operation_id(cfg['id'],info)
            return store.create(actor,dict(operation_id=op,
                                token=draft['token'],items=items),recut=info)
        # Only failed source lookups are excluded. Reassign available alternatives
        # from this same read-only snapshot, without reserving any X account.
        with store.db(True) as db:
            db.execute('DELETE FROM drafts WHERE token=? AND owner=?',(draft['token'],who))


def commission(item):
    data={k:item[k] for k in ('mid','language','accounts','spend','d0','revenue','views')}
    if item.get('edit_mode')=='parent_v1':
        data['edit_mode']='parent_v1'
    return data


def unclaimed(ready, prior, per_channel=1):
    """One native X order supports a single creative per account.

    Keep each cut's recipients together. Overlapping cuts wait for another
    order. All prior intents, including ambiguous ones, consume their places.
    """
    reserved=Counter(a for _,_,m in prior for a in m['accounts'])
    mids={str(m) for m,_,_ in prior}
    parents={m.get('mid') for _,_,m in prior if m.get('mid')}
    used=set()
    result=[]
    for mid,cid,meta in ready:
        if str(mid) in mids or meta.get('mid') in parents:
            continue
        free=[aid for aid in dict.fromkeys(meta['accounts']) if reserved[aid]<per_channel]
        if not free or used.intersection(free):
            continue
        result.append([mid,cid,dict(meta,accounts=free)])
        used.update(free)
        mids.add(str(mid))
        if meta.get('mid'):
            parents.add(meta['mid'])
        if len(result)==200:
            break
    return result
