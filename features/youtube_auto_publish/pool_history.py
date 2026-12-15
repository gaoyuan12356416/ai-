"""Shared, live content reservations. The publication ledger remains authoritative."""
from collections import defaultdict

from .templates import WorkflowError


def content(value):
    cid = str(value or '').strip()
    return '' if cid.startswith('custom_source:') or cid == '0' else cid


def reservations(c, tenant, channel=None, *, exclude_item=0, exclude_task=''):
    """Index both IDs so formerly unlinked material remains protected.

    An active item hands its reservation to the preparation and then to its
    ledger row in transactions. Legacy receipts have no preparation/tenant.
    They block the actual channel without exposing any operator/task data.
    """
    result = defaultdict(dict)

    def add(ch, cid, mid, status):
        for key in (('content', content(cid)), ('material', str(mid or ''))):
            if key[1] and (status == 'published' or key not in result[ch]):
                result[ch][key] = status

    where = ' AND channel_id=?' if channel else ''
    params = (channel,) if channel else ()
    for row in c.execute("""SELECT channel_id,content_id,material_id FROM youtube_channel_pool_item
            WHERE tenant=? AND state IN ('pending','creating') AND channel_id<>'' AND id<>?""" + where,
            (tenant, exclude_item, *params)):
        add(*row, 'busy')
    linked = ''
    if c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='drama_youtube_publish'").fetchone():
        sql = """SELECT l.channel_id,l.content_id,l.source_material_id,l.status,l.video_state,
                 l.public_status,l.unknown_outcome,l.video_id,l.resumable_session_uri,l.schedule_status
                 FROM drama_youtube_publish l LEFT JOIN youtube_auto_preparation p ON p.id=l.preparation_id
                 WHERE (p.tenant=? OR p.id IS NULL) AND (?='' OR coalesce(l.preparation_id,'')<>?)"""
        if any(r[1]=='production_template' for r in c.execute('PRAGMA table_info(drama_youtube_publish)')):
            sql += " AND l.production_template<>'shorts_180_v1'"
        if channel:
            sql += ' AND l.channel_id=?'
        for ch,cid,mid,status,video,public,unknown,video_id,session,schedule in c.execute(
                sql, (tenant, exclude_task, exclude_task, *params)):
            if public == 'succeeded' or video == 'published':
                add(ch,cid,mid,'published')
            elif unknown or status == 'unknown':
                add(ch,cid,mid,'unknown')
            elif status != 'cancelled' and schedule != 'cancelled' and (
                    status != 'failed' or video_id or session):
                add(ch,cid,mid,'busy')
        linked = """ AND NOT EXISTS (SELECT 1 FROM drama_youtube_publish l
                        WHERE l.workflow='reviewed_thumbnail' AND l.preparation_id=p.id)"""
    sql = """SELECT json_extract(body,'$.channel.channel_id'),json_extract(body,'$.material.content_id'),
                    json_extract(body,'$.material.id') FROM youtube_auto_preparation p
             WHERE tenant=? AND id<>? AND json_extract(body,'$.shorts') IS NULL AND state NOT IN ('cancelled','generation_failed','enqueue_failed')"""
    sql += linked
    if channel:
        sql += " AND json_extract(body,'$.channel.channel_id')=?"
    for row in c.execute(sql, (tenant, exclude_task, *params)):
        add(*row, 'busy')
    return result


def conflict(index, cid, mid):
    state = index.get(('content', cid)) or index.get(('material', mid))
    return {'published': '本频道已公开过该剧', 'unknown': '本频道该剧发布结果待核对',
            'busy': '本频道已有同剧待发或处理中'}.get(state, '')


def ensure_free(c, item, task_id=''):
    cid, ch = content(item['content_id']), item['channel_id']
    if not cid:
        raise WorkflowError('content_missing', '缺少内容 ID，请核对后重新入池', 409)
    index = reservations(c, item['tenant'], ch, exclude_item=item['id'], exclude_task=task_id)
    reason = conflict(index[ch], cid, item['material_id'])
    if reason:
        raise WorkflowError('history_changed', reason, 409)
