"""Automatic refill for a channel that explicitly selected the NetShort product."""
import json
from .channel_pool import fingerprint, import_index, iso, upcoming
from .pool_history import conflict
from .templates import WorkflowError, render
from features import maiya_client as api


def card(row):
    from .regular_media import editor_object_sha
    if not row['sha256'] or editor_object_sha(row['url'])!=row['sha256']:
        raise WorkflowError('netshort_signature','麦芽剪辑成片指纹不匹配',409)
    return dict(id=row['material_id'],app_id='3731',content_id=row['cid'],language=row['language'],
        name=row['name'],url=row['url'],duration=str(row['duration_ms']/1000),size=str(row['size']),
        macro_name=row['title'],macro_desc=row['description'] or row['title'],macro_url='',source_job_id='',
        source_kind='custom_source',drama_name=row['title'],drama_status='netshort',thumbnail_url='',
        drama_cover_status='available',drama_cover_url=row['cover'],promotion_provider='netshort')


def refill(planner,key,now):
    """No new scheduler. Populate only an enabled pool's next empty native slot."""
    w=planner.workflow
    template=w.channel_templates.get(*key)
    if template.get('material_product')!=api.PRODUCT:
        return
    def eligible(c):
        pool=c.execute('SELECT * FROM youtube_channel_pool WHERE tenant=? AND channel_id=? AND enabled=1',key).fetchone()
        if not pool or c.execute("""SELECT 1 FROM youtube_channel_pool_item WHERE tenant=? AND channel_id=?
                AND global_pool=0 AND state IN ('pending','creating')""",key).fetchone():
            return False
        used={r[0] for r in c.execute('SELECT at_utc FROM youtube_channel_pool_slot WHERE tenant=? AND channel_id=? AND at_utc>?',(*key,iso(now)))}
        return any(slot not in used for slot in upcoming(json.loads(pool['times']),now))
    with w.db() as c:
        if not eligible(c):
            return
    try:
        rows=api.call('youtube','catalog',uid=template['updated_by'],tenant=key[0],language=template['language'])
        reason='麦芽暂无同语种且未使用的成片'
    except api.Unavailable as exc:
        reason,rows=str(exc),[]
    with w.db(True) as c:
        fresh=c.execute("SELECT version FROM youtube_channel_template WHERE tenant=? AND channel_id=?",key).fetchone()
        if not fresh or fresh[0]!=template['version'] or not eligible(c):
            return
        index=import_index(c,key) if rows else {}
        for row in rows:
            if row['language']!=template['language'] or conflict(index,row['cid'],row['material_id']):
                continue
            try:
                item=card(row)
            except WorkflowError as exc:
                reason=str(exc)
                continue
            position=c.execute('SELECT coalesce(max(position),0)+1 FROM youtube_channel_pool_item WHERE tenant=? AND channel_id=?',key).fetchone()[0]
            c.execute("""INSERT INTO youtube_channel_pool_item(tenant,channel_id,material_id,name,language,
                 fingerprint,confirmed_public_id,owner,owner_name,created_at,position,content_id,app_id,global_pool)
                 VALUES(?,?,?,?,?,?,0,?,?,?,?,?,?,0)""",(*key,item['id'],item['name'],item['language'],
                   fingerprint(item),template['updated_by'],template['updated_by_name'],iso(now),position,item['content_id'],'3731'))
            c.execute("UPDATE youtube_channel_pool SET version=version+1,reason='' WHERE tenant=? AND channel_id=?",key)
            return
        c.execute("UPDATE youtube_channel_pool SET reason=? WHERE tenant=? AND channel_id=? AND reason<>?",(reason,*key,reason))


def media(workflow,actor,claim):
    from .regular import RegularPublication
    try:
        row=api.call('youtube','detail',mid=claim['material_id'])
    except api.Unavailable as exc:
        raise WorkflowError('netshort_material',str(exc),409) from None
    material=card(row)
    if (material['id']!=claim['material_id'] or material['content_id']!=claim['content_id']
            or fingerprint(material)!=claim['fingerprint']):
        raise WorkflowError('netshort_identity','麦芽正式成片或语种变化，请重新选材',409)
    # Use the same owner-scoped preview, file fingerprint and final human approval as regular editor outputs.
    regular=RegularPublication(workflow)
    try:
        item=regular._save(actor,material,dict(row,task_id=row['task'],snapshot=False))
    finally:
        regular.pool.shutdown(wait=True)
    return material,{k:item[k] for k in ('material_id','sha256','size_bytes','width','height','duration_ms',
                                         'task_id','version','source_identity','snapshot')}


def compose(actor,material,channel,operation):
    try:
        data=api.prepare('youtube',actor['user_id'],material['id'],material['content_id'],str(channel['id']),
            tenant=actor['tenant_key'],external=channel['channel_id'],name=channel.get('name',''),
            operation=operation,url=material['url'],language=material['language'],comment=bool(channel.get('comment_eligible')))
    except api.Unavailable as exc:
        raise WorkflowError('netshort_copy',str(exc),409) from None
    material['netshort_promotion']={k:data[k] for k in ('link_id','short_url','external_id','origin')}
    return {field:render(data['copy'][field],material,field) for field in ('title','description','comment')}


def recheck(body):
    m=body['material']
    actor=body['creator']
    try:
        data=api.call('youtube','check',uid=actor['user_id'],tenant=actor['tenant_key'],
                      mid=m['id'],cid=m['content_id'],url=m['url'])
    except api.Unavailable as exc:
        raise WorkflowError('netshort_material',str(exc),409) from None
    if (data['sha256']!=body['regular_media']['sha256']
            or m['netshort_promotion']['external_id']!=body['channel']['channel_id']
            or body['description'].count(m['netshort_promotion']['short_url'])!=1):
        raise WorkflowError('netshort_mismatch','麦芽素材指纹或频道链接不一致',409)
