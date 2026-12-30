"""NetShort social preparation. Drafts are private and never consumed by a post scheduler."""
from datetime import datetime
import hashlib
import json
import re

from ai_video_editing.catalog import decode_key, environment_file
from ai_video_editing.runtime import check, Fault, packed, owner
from ai_video_editing.smart_model import model_json
from ai_video_editing.youtube_material import unpack
from ai_video_editing.youtube_material_io import MaterialIO
from . import netshort, netshort_targets as targets, netshort_copy as copy, netshort_evidence, netshort_redirect
from .store import TZ, now

MARK = copy.MARK
LANES = ('x','fb','youtube')


def material(store, actor, task):
    check(isinstance(task,str) and re.fullmatch('at_[0-9a-f]{32}',task), 'task','请选择已入库的麦芽成片')
    with store.db() as db:
        row = db.execute("""SELECT m.*,b.owner AS creator,b.batch,t.target FROM ai_youtube_final_material m
            JOIN netshort_material_binding b ON b.task_id=m.task_id
            JOIN outputs o ON o.id=m.task_id JOIN targets t ON t.id=o.target
            WHERE m.task_id=?""",(task,)).fetchone()
    check(row and (row['creator']==owner(actor) or (actor['admin'] and
          json.loads(row['creator'])[0] == actor['tenant_key'])), 'material','未找到可用的麦芽成片',404)
    item, target = unpack(row), json.loads(row['target'])
    req, drama = item['request'], item['drama']
    check(item['material_id'] and item['receipt_id'] and item['sha256'] and
          req['app_id']==drama['product_id']==3731 and target['catalog']==drama['product']=='netshort'
          and drama['target_name']==netshort.NAME and target['key']==drama['source_key']
          and target['content_id']==req['content_id']==drama['content_id']
          and target['language']==req['language']==drama['language'],
          'identity','成片与麦芽入库回执不匹配',409)
    store.sources.product(actor,3731)
    info = netshort.library().exact(decode_key(target['key'],'netshort'))
    check(info['language']==target['language'] and info['cid']==target['content_id'],
          'version','原剧版本已变化',409)
    mid, receipt, error = MaterialIO(store.sources.cat.platform).formal(item)
    check((mid,receipt)==(item['material_id'],item['receipt_id']),'receipt',
          error or '正式素材已不可用，请核对入库回执',409)
    return dict(info,task=task,batch=row['batch'],material_id=mid,receipt_id=receipt,sha256=item['sha256'],
                url=req['url'],duration_ms=item['duration_ms'],width=item['width'],height=item['height'])


def channels():
    raw=environment_file('/etc/default/netshort-cps').get('NETSHORT_CHANNELS','')
    return list(dict.fromkeys(c.strip() for c in raw.split(',') if c.strip()))


def parameters(media, lane, dest, channel):
    payload=dict(linkType=1, channelNo=channel,shortPlayId=media['cid'],subChannel=lane,
                 subId=dest['external'],customExt='m'+media['material_id'])
    key=hashlib.sha256(packed(payload).encode()).hexdigest()
    return dict(payload,requestId='netshort:'+key)


def link(cookie, payload):
    result=targets.local_api(cookie,'/api/netshort/links',payload)
    check(all(str(result.get(k,''))==str(v) for k,v in payload.items()),
          'identity','推广回执与剧目或渠道不符，请核对原请求',409)
    state=result.get('state')
    if state!='succeeded':
        raise Fault('link_status', '推广链接被拒绝，请核对渠道与建链记录' if state=='rejected'
                    else '链接结果待核对，请先查看麦芽原建链记录',409)
    url=next((result[k] for k in ('shortLinkUrl','linkUrl') if netshort_redirect.safe_target(result.get(k))),None)
    check(result.get('linkId') and url,'link','推广回执缺少可信的麦芽地址，请核对原记录',409)
    return dict(id=str(result['linkId']),url=url,request=payload['requestId'])


def compose(media,lane,dest,fields,scheduled,receipt=None):
    fields=copy.validate(lane,fields,dest)
    url=(receipt or {}).get('url') or MARK
    text=copy.render(media,lane,dest,fields,url)
    return dict(platform=lane,account_id=dest['id'],external_id=dest['external'],
                group_id=dest.get('group_id',''),app_id=3731,product=netshort.NAME,catalog='netshort',
                content_id=media['cid'],series_code=media['series_code'],language=media['language'],
                material_id=media['material_id'],media_url=media['url'],source_sha256=media['sha256'],
                duration_ms=media['duration_ms'],scheduled_bj=scheduled,copy=text,
                cover=media['cover'] if lane=='youtube' else '',link_id=(receipt or {}).get('id',''))


def scheduled_time(value):
    if not value:
        return ''
    try:
        dt=datetime.strptime(value,'%Y-%m-%dT%H:%M').replace(tzinfo=TZ)
    except (TypeError,ValueError):
        raise Fault('date','请填写北京时间') from None
    check(dt>datetime.now(TZ),'date','请使用未来的计划时间，或留空',409)
    return dt.strftime('%Y-%m-%dT%H:%M')


def draft_key(actor, media, lane, dest):
    return hashlib.sha256(packed([owner(actor),media['material_id'],lane,dest['external']]).encode()).hexdigest()


def saved(store, actor, media, lane):
    with store.db() as db:
        return [json.loads(row[0]) for row in db.execute("""SELECT data FROM netshort_social_draft
               WHERE owner=? AND task=? AND lane=? ORDER BY updated DESC""",
               (owner(actor),media['task'],lane))]


def previous_x(db,actor,media,exclude):
    rows=db.execute("""SELECT d.data FROM netshort_social_draft d
            JOIN netshort_material_binding b ON b.task_id=d.task
            WHERE d.owner=? AND d.lane='x' AND d.id<>? AND b.short_play_id=? AND b.language=?
            ORDER BY d.updated DESC""",(owner(actor),exclude,media['cid'],media['language']))
    return [json.loads(r[0])['fields']['body'] for r in rows]


def save(store, actor, media, lane, dest, fields, scheduled, channel, previous, receipt, titles=()):
    key=draft_key(actor,media,lane,dest)
    data=dict(key=key,version=previous+1, target=dest, fields=fields, planned=scheduled,
              channel=channel,link=receipt, updated=now(), state='draft', titles=list(titles),
              payload=compose(media,lane,dest,fields,scheduled,receipt))
    with store.db(True) as db:
        old=db.execute('SELECT version FROM netshort_social_draft WHERE id=?',(key,)).fetchone()
        check((old[0] if old else 0)==previous, 'version','草稿有更新，请刷新后重试',409)
        if lane=='x':
            others=previous_x(db,actor,media,key)
            check(copy.key(fields['body']) and all(copy.key(t)!=copy.key(fields['body']) for t in others),
                  'duplicate','同剧 X 文案需要不同的剧情切入点，不能只换链接或标签',409)
        db.execute("""INSERT INTO netshort_social_draft(id,owner,task,lane,version,updated,data)
                   VALUES(?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET version=excluded.version,
                   updated=excluded.updated,data=excluded.data""",
                   (key,owner(actor),media['task'],lane,data['version'],data['updated'],packed(data)))
    return data


def api(store, actor, action, body, cookie=''):
    check(isinstance(body,dict),'request','请检查请求格式')
    lane=body.get('lane')
    check(action in ('options','generate','save','link') and lane in LANES,'action','无效的准备操作')
    media=material(store,actor,body.get('task'))
    choices=targets.discover(store.sources,actor,media,lane,cookie)
    history=saved(store,actor,media,lane)
    if action=='options':
        return dict(choices,media=media,channels=channels(),drafts=history)
    dest=next((d for d in choices['items'] if d['id']==body.get('target') and
               d['external']==body.get('external') and d.get('group_id','')==body.get('group_id','')),None)
    check(dest,'target','账号、主页或频道不再匹配当前成片，请刷新候选',409)
    key=draft_key(actor,media,lane,dest)
    old=next((d for d in history if d['key']==key),{})
    previous=old.get('version',0)
    check(body.get('version',0)==previous,'version','草稿有更新，请刷新后重试',409)
    scheduled=scheduled_time(body.get('planned'))
    channel=body.get('channel','')
    check(not channel or channel in channels(),'channel','请重新选择麦芽推广渠道',409)
    titles=old.get('titles',[])
    if action=='generate':
        previous_texts=[r['fields'].get('body') or r['fields'].get('title','') for r in history]
        if lane=='x':
            with store.db() as db:
                previous_texts=previous_x(db,actor,media,'') or previous_texts
        source=dict(media,moments=netshort_evidence.read(store,media))
        fields,titles=copy.generate(model_json,source,lane,dest,previous_texts)
    else:
        check(isinstance(body.get('fields'),dict),'fields','请先准备文案')
        fields=copy.validate(lane,body['fields'],dest)
    receipt=old.get('link') if old.get('channel')==channel else None
    if action=='link' and not receipt:
        check(channel,'channel','请先选择麦芽推广渠道')
        receipt=link(cookie,parameters(media,lane,dest,channel))
    if receipt and not receipt['url'].startswith(netshort_redirect.BASE):
        check(receipt['request']==parameters(media,lane,dest,channel)['requestId'],
              'link','推广链接与当前账号不匹配，请核对原记录',409)
        receipt=netshort_redirect.bind(store,owner(actor),media,lane,dest['external'],receipt)
    return save(store,actor,media,lane,dest,fields,scheduled,channel,previous,receipt,titles)
