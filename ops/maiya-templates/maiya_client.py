"""Internal NetShort preparation adapter shared by the three native publishers."""
import json
import socket

PRODUCT = '麦芽社媒素材'
SOCKET = '/run/maiya-templates/api.sock'
X_BODY = '{{url}}\n{{drama_name}}\n{{desc}}\n#NetShort'
FB_BODY = '{{drama_name}}\n{{desc}}\n#NetShort'


class Unavailable(RuntimeError):
    pass


def selected(config):
    return PRODUCT in (config.get('material_products') or ())


def call(lane, action, **data):
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(165 if action == 'prepare' else 35)
            sock.connect(SOCKET)
            sock.sendall((json.dumps(dict(data,lane=lane,action=action))+'\n').encode())
            with sock.makefile('rb') as f:
                reply=json.loads(f.readline(16*1024*1024))
    except (ValueError, OSError):
        raise Unavailable('麦芽素材或文案服务暂不可用，请核对原任务回执') from None
    if not reply.get('ok'):
        raise Unavailable(reply.get('message') or '未取得麦芽素材回执')
    return reply['result']


def prepare(lane, uid, mid, cid, target, **kwargs):
    data = call(lane,'prepare',uid=str(uid),mid=str(mid),cid=str(cid),target=str(target),**kwargs)
    if (data['material_id']!=str(mid) or data['content_id']!=str(cid) or data['platform']!=lane
            or data['account_id']!=str(target) or not data['link_id']
            or not data['short_url'].startswith('https://ai.yingliangads.com/n/')
            or data['copy']['description' if lane=='youtube' else 'body'].count(data['short_url'])!=1):
        raise Unavailable('麦芽文案或短链与当前素材、账号不一致')
    return data
