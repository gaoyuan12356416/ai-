"""Match each X channel once and carry its decision through the actual 3214 receipt."""
from collections import Counter, defaultdict, deque
from decimal import Decimal
import json
import logging
import os
from pathlib import Path
import subprocess
import sys
import time

from ai_video_editing.runtime import check, packed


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


def allocate(data, cooling, generated, unavailable=()):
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
    choices = {}
    for aid,a in channels.items():
        options = set(a.pop('options'))
        choices[aid] = [m for m in rows if m in options]
        for mid in choices[aid]:
            edges[mid].append(aid)
        if not choices[aid] and not a['reason']:
            a['reason'] = '原剧不可用' if options.intersection(unavailable) else '母素材或同剧冷却'
    assigned = {}
    def augment(root):
        queue, parent, visited = deque([root]), {root:None}, set()
        while queue:
            mid = queue.popleft()
            for aid in edges[mid]:
                if aid in visited:
                    continue
                visited.add(aid)
                prev = assigned.get(aid)
                if prev is None:
                    while True:
                        assigned[aid] = mid
                        if mid == root:
                            return True
                        mid, aid = parent[mid]
                if prev not in parent:
                    parent[prev] = (mid,aid)
                    queue.append(prev)
        return False
    for mid in rows:
        edges[mid].sort(key=lambda aid:len(choices[aid]))
        for _ in range(min(data.get('available',{}).get(mid,data['capacity']),len(edges[mid]))):
            if not augment(mid):
                break
    for aid,a in channels.items():
        mid = assigned.get(aid)
        if not mid:
            a['reason'] = a['reason'] or '符合条件的成片已达频道上限'
            continue
        rows[mid]['accounts'].append(aid)
        a.update(mid=mid,rank=choices[aid].index(mid)+1)
    picks = [v for v in rows.values() if v['accounts']]
    for v in picks:
        v['maximum'] = min(channels[aid]['maximum'] for aid in v['accounts'])
    return dict({k:v for k,v in data.items() if k not in ('channels','candidates')},
                picks=picks,channels=list(channels.values()),matched=len(assigned),
                reasons=dict(Counter(a['reason'] for a in channels.values() if a['reason'])))


def plan(cfg,who,day,cooling,generated):
    return allocate(inputs(cfg,who,day),cooling,generated)


def start(store,actor,who,cfg,day,cooling,generated,*,manual=False,supersedes=None):
    data = inputs(cfg,who,day)
    data['catalog_count'] = len({r['mid'] for r in data['candidates']})
    data['matched_materials'] = len({m for a in data['channels'] for m in a['options']})
    if manual:
        data['manual'] = True
    omitted = set()
    while True:
        info = allocate(data,cooling,generated,omitted)
        info.update(day=day.isoformat(),skipped=sorted(omitted))
        if cfg.get('edit_mode')=='parent_v1':
            info['edit_mode']='parent_v1'
            for pick in info['picks']:
                pick['edit_mode']='parent_v1'
        if supersedes:
            info['supersedes']=supersedes
        if not info['picks']:
            with store.db(True) as db:
                db.execute("""INSERT OR IGNORE INTO recut_run(template,day,version,info,stage,error,updated)
                    VALUES(?,?,?,?,?,?,?)""",(cfg['id'],info['day'],cfg['version'],packed(info),'无合格素材',
                    '、'.join(f'{k} {n}' for k,n in info['reasons'].items()),time.time()))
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
            op=('recut-parent:' if supersedes else 'recut:')+cfg['id']+':'+info['day']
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


def unclaimed(ready, prior):
    """All prior intents count, including unknown outcomes and partial submissions."""
    mids, taken = set(), set()
    for mid,cid,meta in prior:
        mids.add(mid)
        taken.update(meta['accounts'])
    result = []
    for mid,cid,meta in ready:
        free = [aid for aid in meta['accounts'] if aid not in taken]
        if mid not in mids and free:
            result.append([mid,cid,dict(meta,accounts=free)])
            mids.add(mid)
            taken.update(free)
    return result
