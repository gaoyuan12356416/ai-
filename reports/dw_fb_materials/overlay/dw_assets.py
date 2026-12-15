"""Adapter for manual B-group selections. No COS or Meta credentials in this service."""
import json
import re
import socket
from urllib.parse import urlsplit

from .core import DomainError


def private(mid):
    return bool(re.fullmatch(r'814[0-9]{10}',str(mid)))


def fetch(actor, mid, *, execute=False):
    from .sources import SourceRepository, AI_SOURCE_HOST
    payload = dict(id=str(mid),actor={k:actor[k] for k in ('tenant_key','user_id')},execute=execute)
    try:
        with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as conn:
            conn.settimeout(23)
            conn.connect('/run/dw-fb-materials/publish.sock')
            conn.sendall(json.dumps(payload).encode()+b'\n')
            with conn.makefile('rb') as reader:
                data = json.loads(reader.readline(65537))
        if data.get('error') in (400,403,404,409):
            raise DomainError('dw_asset_denied','当前账号无权使用此 B 组素材，请从报表重新带入',403)
        row = data['source']
        source = SourceRepository._material(row,manual=True)
        u = urlsplit(source['media_url'])
        if (not private(mid) or source['material_id']!=str(mid) or u.netloc!=AI_SOURCE_HOST or u.query or
                not re.fullmatch(r'/private/dw-fb-materials/[a-f0-9]{32}\.mp4',u.path)):
            raise ValueError('identity mismatch')
        source['drama_name'] = row.get('drama_name') or ''
        source['description_status'] = 'missing'
        source['dw_private'] = True
        delivery = data.get('delivery','')
        if execute and (not delivery.startswith(source['media_url']+'?') or not urlsplit(delivery).query):
            raise ValueError('private URL unavailable')
        return source,delivery
    except DomainError:
        raise
    except Exception:
        raise DomainError('dw_asset_unavailable','B 组素材暂不可用，请检查视频时长和剧 ID 后重试',503) from None


def for_execution(task,snap):
    if (task.get('source_kind')!='manual' or task['processing_mode']!='original' or 'pool' in snap
            or not snap['material'].get('dw_private') or task['tenant_key']!=snap['actor']['tenant_key']
            or task['owner_user_id']!=snap['actor']['user_id']):
        raise DomainError('dw_asset_scope','B 组素材仅供本人手动发布原片',403)
    return fetch(snap['actor'],task['material_id'],execute=True)


def draft(value,actor=None):
    """Only an ID goes into the ordinary draft. Resolve again on an authorized read."""
    if not isinstance(value,dict) or not isinstance(value.get('materials'),list):
        return value
    items = []
    for m in value['materials']:
        mid = m.get('material_id') if isinstance(m,dict) else None
        if not private(mid):
            items.append(m)
            continue
        item = {'material_id':str(mid)}
        if actor is not None:
            try:
                source,_ = fetch(actor,mid)
                item.update({k:source[k] for k in ('material_name','content_id','language','drama_name','duration_seconds')})
            except DomainError:
                item['material_name'] = 'B 组素材暂不可用，请检查权限或移除'
        items.append(item)
    return dict(value,materials=items)
