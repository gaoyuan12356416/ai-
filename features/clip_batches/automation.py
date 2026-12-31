"""Shared source, schedule and exact publishing bindings for clip templates."""
from collections import Counter
from datetime import timedelta
import sqlite3
import re

from ai_video_editing.runtime import check, Fault
from . import recap_board, recut_rank, recut_schedule

CATALOG = 'catalog'
PRODUCTS = {1479:'Dramawave',3214:'Dramawave',3360:'Moboreels',2373:'Moboshort',
            3642:'社媒moboreel',3731:'麦芽社媒素材'}


def lanes(product):
    return ('fb','x','tt') if product in (1479,3214) else ('fb','x')


def key(item):
    return item['channel']+':'+item['template']


def bindings(p):
    if p.get('targets'):
        return p['targets']
    return [dict(channel=p['channel'],template=p['template'])] if p.get('channel') else []


def selection(cfg, raw):
    kind = raw.get('kind','boards' if cfg['catalog']=='netshort' else 'rank')
    p = dict(source=CATALOG, kind=kind, daily=raw.get('daily',1),
             copies=raw.get('copies',cfg.get('default_count',1)))
    check(all(type(p[k]) is int and p[k]>0 for k in ('daily','copies')),
          'count','每次选剧数和每剧条数请填写正整数')
    if kind=='boards':
        check(cfg['catalog']=='netshort' and (cfg.get('boards') or not raw.get('scheduled')),
              'boards','请勾选麦芽官网榜单，或改为指定 ID')
    elif kind=='rank':
        check(cfg['catalog'] in ('moboreels','dramawave'),'ranking','请选择当前产品可用的榜单')
    else:
        check(kind in ('resource','drama') or (kind=='material' and cfg['style']=='dw_highlight' and cfg['catalog']!='netshort'),
              'input','请选择自动选剧方式')
        rows=raw.get('rows',[])
        check(isinstance(rows,list) and (rows or not raw.get('scheduled')), 'input','请填写自动制作的 ID 和数量')
        ids={}
        for row in rows:
            check(isinstance(row,dict),'input','请检查自动选剧条目')
            value=str(row.get('id') or '').strip()
            count=row.get('count',p['copies'])
            check(re.fullmatch('[A-Za-z0-9][A-Za-z0-9_-]{0,127}',value) and value not in ids
                  and type(count) is int and count>0,'input','请填写不重复的 ID 和正整数条数')
            ids[value]=count
        p['rows']=[dict(id=k,count=v) for k,v in ids.items()]
    return p


def normalize(cfg, data):
    """Keep legacy single-target snapshots readable, including paid X assignments."""
    raw=data.get('recut')
    if raw is None and 'recut' not in cfg:
        return
    check(isinstance(raw,dict),'config','请检查自动执行设置')
    p=cfg.get('recut')
    if p is None:
        p=selection(cfg,raw)
    scheduled=raw.get('scheduled',cfg['style']==recut_rank.STYLE)
    check(type(scheduled) is bool,'config','请检查自动执行开关')
    p['scheduled']=scheduled
    recut_schedule.normalize(p,raw)
    paid=p['source']==recut_rank.PAID
    values=raw.get('targets',[])
    check(isinstance(values,list),'destination','请检查关联的发布模板')
    single=dict(channel=raw.get('channel',''),template=raw.get('template',''))
    if single['channel']!='' or single['template']!='':
        check('targets' not in raw or paid,'destination','请勿同时提交两套发布设置')
        if not values:
            values=[single]
        elif paid:
            check(values[0]==single,'destination','投放收入选材的首个目标应为关联的 X 画像模板')
    selected=[]
    seen=set()
    for item in values:
        check(isinstance(item,dict) and item.get('channel') in lanes(cfg['product_id'])
              and isinstance(item.get('template'),str) and re.fullmatch('[1-9][0-9]{0,17}',item['template']),
              'destination','请选择对应产品的发布模板')
        check(key(item) not in seen,'destination','同一个发布模板只需选择一次')
        seen.add(key(item))
        selected.append(dict(channel=item['channel'],template=item['template']))
    p.update(channel='',template='')
    if len(selected)==1 or paid:
        p.update(selected[0])
    if len(selected)>1:
        p['targets']=selected
    if p['source']==CATALOG and not (scheduled or selected or raw.get('rows') or raw.get('keep')
                                     or raw.get('source')==CATALOG):
        return
    from .sources import PRODUCTS as catalogs
    check(not selected or catalogs.get(cfg['product_id'])==cfg['catalog'],
          'product','自动发布的入库产品必须对应所选剧库')
    cfg['recut']=p


def freeze(platform, who, cfg, data, prior):
    """Check each selected template version and pin it to the new plan."""
    from . import recut_publish
    p=cfg['recut']
    selected=bindings(p)
    if not selected:
        return
    if prior and not cfg['enabled'] and bindings(prior.get('recut',{}))==selected and cfg['product_id']==prior['product_id']:
        for k in ('destination','destinations'):
            if k in prior:
                cfg[k]=prior[k]
        return
    versions=data.get('destination_versions',{})
    check(isinstance(versions,dict),'destination_changed','请检查发布模板版本')
    counts=Counter(v['channel'] for v in selected)
    destinations={}
    for target in selected:
        lane=target['channel']
        expected=versions.get(key(target))
        if expected is None and counts[lane]==1:
            expected=versions.get(lane,data.get('destination_version') if len(selected)==1 else None)
        try:
            dest=recut_publish.resolve(platform,who,recap_board.for_target(cfg,target))
        except Fault as exc:
            raise Fault(exc.code,f"{lane.upper()} #{target['template']} · {exc.message}",exc.status) from exc
        check(type(expected) is int and expected==dest['version'],'destination_changed',
              f"{lane.upper()} #{target['template']} 发布模板版本已更新，请重新选择后保存",409)
        destinations[key(target)]=dest
    if p['channel']:
        cfg['destination']=destinations[key(p)]
    if len(selected)>1:
        cfg['destinations']=destinations
        recap_board.shared_duration(cfg)


def recent_ids(store,cfg,day):
    with store.db() as db:
        return {r[0] for r in db.execute("""SELECT DISTINCT json_extract(t.target,'$.input_id')
            FROM targets t JOIN batches b ON t.batch=b.id WHERE json_extract(b.config,'$.id')=?
            AND b.created>=? AND (t.done=0 OR EXISTS (SELECT 1 FROM outputs o WHERE o.target=t.id
            AND json_extract(o.output,'$.status')='ready'))""",(cfg['id'],(day-timedelta(days=7)).isoformat()))}


def ranked_preview(store,cfg,day):
    """Resolve only enough of the per-language rankings to fill this run."""
    try:
        _,ids,_=recap_board.board(cfg['catalog'],day,cfg['languages'])
    except (OSError,ValueError,KeyError,sqlite3.Error) as exc:
        raise Fault('ranking','今日榜单暂不可读取',503) from exc
    check(ids,'ranking','今日榜单暂无匹配剧目',503)
    p=cfg['recut']
    recent=recent_ids(store,cfg,day)
    order=sorted(ids,key=lambda value:value in recent)
    kind='resource' if cfg['catalog']=='moboreels' else 'drama'
    needed=min(p['daily'],cfg.get('max_materials',p['daily']))
    result=[]
    valid=set()
    width=min(needed,20)
    start=0
    while start<len(order) and len(valid)<needed:
        rows=[dict(id=k,count=p['copies']) for k in order[start:start+width]]
        group=store.sources.preview(cfg,kind,rows)
        result.extend(group)
        valid.update(v['id'] for v in group if v.get('count') and not v.get('error'))
        start+=width
        width=min(20,width*2)
    return result


def scheduled(store,actor,cfg,day,slot,at):
    p=cfg['recut']
    request=dict(template_id=cfg['id'],version=cfg['version'],kind=p['kind'])
    if p['kind'] not in ('rank','boards'):
        request['rows']=p['rows']
    view=store.preview(actor,request,scheduled=True)
    rows=[v for v in view['items'] if v.get('count') and not v.get('error')]
    ranked=p['kind'] in ('rank','boards')
    if p['kind']=='boards':
        recent=recent_ids(store,cfg,day)
        rows.sort(key=lambda v:v['id'] in recent)
    chosen=set()
    used=set()
    items=[]
    left=cfg.get('max_materials')
    for v in rows:
        sig=(v['content_id'],v['language'])
        if sig in used or (ranked and v['id'] not in chosen and len(chosen)>=p['daily']):
            continue
        count=v['count'] if left is None else min(v['count'],left)
        if not count:
            break
        items.append(dict(key=v['key'],count=count))
        used.add(sig)
        chosen.add(v['id'])
        if left is not None:
            left-=count
    info=dict(day=day.isoformat(),slot=slot,scheduled_at=at,picks=[],source=p['kind'])
    if not items:
        problem=next((v['error'] for v in view['items'] if v.get('error')), '暂无符合模板语言和剧集范围的剧目')
        recut_schedule.no_batch(store,cfg,info,'无可用剧目',problem)
        return
    return store.create(actor,dict(operation_id=recut_schedule.operation_id(cfg['id'],info),
                        token=view['token'],items=items),recut=info)
