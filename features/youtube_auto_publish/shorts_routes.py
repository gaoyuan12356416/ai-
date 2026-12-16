"""Shorts routes inherit the publishing permission and Feishu Cookie checks."""
import logging
import re
import time
import uuid
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from threading import Lock
from . import shorts_store as db
from .templates import WorkflowError


_pool = ThreadPoolExecutor(max_workers=2,thread_name_prefix='yt-shorts')
_lock = Lock()
_requests = {}


@dataclass
class _Request:
    actor: tuple
    started: float
    future: Future
    manual_template: str = ''
    operation: str = ''


def _publish_now(w,actor,tid,body):
    """Finish both stages even if the browser disconnects after acceptance."""
    from .shorts_plan import execute
    data = dict(version=body['version'], mode='template', publish_at='')
    preview = execute(w,actor,tid,data)
    if not any(row['status']=='pending' for row in preview['rows']):
        return dict(status='skipped',skipped=preview['skipped'],
                    reason=next((r['reason'] for r in preview['rows'] if r.get('reason')), '没有匹配的素材'))
    return execute(w,actor,tid,dict(data,operation_id=body['operation_id'],
                                  preview_hash=preview['preview_hash']),commit=True)


def submit(w,actor,tid,body,commit,*,manual=False):
    from .shorts_plan import execute
    key = w._actor(actor)
    if manual:
        db.check(set(body)=={'version','operation_id'} and type(body['version']) is int
                 and isinstance(body['operation_id'],str) and re.fullmatch('[a-zA-Z0-9_-]{8,128}',body['operation_id']),
                 '请提供模板版本与本次操作标识')
        with w.db() as c:
            db.template(w,c,actor,tid,body['version'])
    now = time.monotonic()
    token = uuid.uuid4().hex
    with _lock:
        for old,item in list(_requests.items()):
            if item.future.done() and now-item.started > 1800:
                del _requests[old]
            elif manual and item.actor==key and item.manual_template==tid and (
                    not item.future.done() or item.operation==body['operation_id']):
                return dict(request_id=old,pending=True)
        db.check(sum(not item.future.done() for item in _requests.values())<12,
                 '选材正在进行，请稍后重试','busy',429)
        if manual:
            future = _pool.submit(_publish_now,w,actor,tid,body)
            _requests[token] = _Request(key,now,future,tid,body['operation_id'])
        else:
            _requests[token] = _Request(key,now,_pool.submit(execute,w,actor,tid,body,commit=commit))
    return dict(request_id=token,pending=True)


def route(w,actor,method,path,body,refresh=False):
    if method=='GET':
        m = re.fullmatch(r'/requests/([0-9a-f]{32})',path)
        if m:
            with _lock:
                row = _requests.get(m[1])
            db.check(row and w._actor(actor)==row.actor,'请求已过期，请核对执行记录','not_found',404)
            return row.future.result() if row.future.done() else dict(pending=True,request_id=m[1])
        if path=='/channels':
            return w.channel_list(actor,refresh=refresh)
        if path=='/templates':
            key = w._actor(actor)
            with _lock:
                pending = {r.manual_template:token for token,r in _requests.items()
                           if r.manual_template and r.actor==key and not r.future.done()}
            result = db.listing(w,actor)
            for item in result['items']:
                if str(item['id']) in pending:
                    item['pending_publish'] = pending[str(item['id'])]
            return result
        m = re.fullmatch(r'/runs(?:/(\d+))?',path)
        if m:
            return db.runs(w,actor,m[1])
        m = re.fullmatch(r'/templates/(\d+)/inventory',path)
        if m:
            return db.inventory(w,actor,m[1])
    if method=='POST':
        db.check(isinstance(body,dict),'请求格式不正确')
        db.check(w.enabled,'YouTube 自动发布暂未启用','feature_disabled',503)
        if path=='/templates':
            return db.save(w,actor,None,'',body)
        m = re.fullmatch(r'/templates/(\d+)/publish-now',path)
        if m:
            return submit(w,actor,m[1],body,True,manual=True)
        m = re.fullmatch(r'/templates/(\d+)(?:/(enable|disable|inventory|preview|run))?',path)
        if m:
            if m[2]=='inventory':
                return db.inventory(w,actor,m[1],body)
            if m[2] in ('preview','run'):
                return submit(w,actor,m[1],body,commit=m[2]=='run')
            return db.save(w,actor,m[1],m[2],body)
        m = re.fullmatch(r'/runs/(\d+)/(retry|release)',path)
        if m:
            from .shorts_worker import retry
            return retry(w,actor,m[1],body.get('task_id'),body.get('publish_at'),m[2]=='release')
    raise WorkflowError('not_found','操作不存在',404)


def dispatch(handler,actor,path,app):
    send = app['json_response']
    try:
        payload = None
        if handler.command=='POST':
            payload = handler._youtube_auto_json(256*1024)
            if payload is None:
                return
        from urllib.parse import urlsplit, parse_qs
        refresh = parse_qs(urlsplit(handler.path).query).get('refresh') == ['1']
        result = route(app['get_youtube_auto_service'](),actor,handler.command,path,payload,refresh)
        send(handler,200,result,no_store=True)
    except WorkflowError as ex:
        send(handler,ex.status,dict(error=ex.code,message=str(ex)),no_store=True)
    except Exception as ex:
        logging.error('YouTube Shorts request failed %s',type(ex).__name__)
        send(handler,503,dict(error='shorts_unavailable',message='请求未完成，请刷新执行记录后核对'),no_store=True)
