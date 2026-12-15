"""Shorts routes inherit the publishing permission and Feishu Cookie checks."""
import logging
import re
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from threading import Lock
from . import shorts_store as db
from .templates import WorkflowError


_pool = ThreadPoolExecutor(max_workers=2,thread_name_prefix='yt-shorts')
_lock = Lock()
_requests = {}


def submit(w,actor,tid,body,commit):
    from .shorts_plan import execute
    key = w._actor(actor)
    now = time.monotonic()
    token = uuid.uuid4().hex
    with _lock:
        for old,(_,at,future) in list(_requests.items()):
            if future.done() and now-at > 1800:
                del _requests[old]
        db.check(sum(not f.done() for _,_,f in _requests.values())<12,
                 '选材正在进行，请稍后重试','busy',429)
        _requests[token]=(key,now,_pool.submit(execute,w,actor,tid,body,commit=commit))
    return dict(request_id=token,pending=True)


def route(w,actor,method,path,body,refresh=False):
    if method=='GET':
        m = re.fullmatch(r'/requests/([0-9a-f]{32})',path)
        if m:
            with _lock:
                row = _requests.get(m[1])
            db.check(row and w._actor(actor)==row[0],'请求已过期，请核对执行记录','not_found',404)
            return row[2].result() if row[2].done() else dict(pending=True,request_id=m[1])
        if path=='/channels':
            return w.channel_list(actor,refresh=refresh)
        if path=='/templates':
            return db.listing(w,actor)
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
