"""Loopback-only API. Never trusts identity or permission headers from the client."""
from contextlib import closing
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import time
import traceback
from urllib.parse import urlsplit,parse_qs,quote

import excel
import report
import teams
from source import log

PREFIX='/api/editor-insights/'


class Access(Exception):
    def __init__(self,code,message):
        self.code=code
        super().__init__(message)


def authenticate(cookie):
    if not cookie:
        raise Access(401,'请先使用飞书登录')
    try:
        with closing(http.client.HTTPConnection('127.0.0.1',8787,timeout=6)) as conn:
            conn.request('GET','/api/ui/topbar',headers={'Cookie':cookie})
            response=conn.getresponse()
            if response.status in (401,403):
                raise Access(401,'请先使用飞书登录')
            if response.status!=200:
                raise Access(503,'暂时无法核实登录状态')
            data=json.loads(response.read())
    except (ValueError,http.client.HTTPException,OSError):
        raise Access(503,'暂时无法核实登录状态') from None
    user=data.get('user') or {}
    if data.get('authenticated') is not True or not user.get('user_id'):
        raise Access(401,'请先使用飞书登录')
    return user


def authorize(user,admin_only=False):
    if user.get('is_admin') is True:
        return
    if admin_only or (user.get('permissions') or {}).get('editor_insights') is not True:
        raise Access(403,'只有管理员可以维护分组' if admin_only else '请联系管理员开通「剪辑师与运营组统计」权限')


class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args):
        pass

    def send(self,status,value,filename=''):
        payload=value if filename else json.dumps(value,ensure_ascii=False,allow_nan=False,separators=(',',':')).encode('utf8')
        self.send_response(status)
        self.send_header('Content-Type','application/vnd.openxmlformats-officedocument.spreadsheetml.sheet' if filename else 'application/json; charset=utf-8')
        if filename:
            self.send_header('Content-Disposition',"attachment; filename*=UTF-8''"+quote(filename))
        self.send_header('Cache-Control','private, no-store')
        self.send_header('Content-Length',str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def route(self):
        started=time.perf_counter()
        url=urlsplit(self.path)
        if url.path=='/health':
            return self.send(200,dict(ready=bool(report.edition())))
        if not url.path.startswith(PREFIX):
            raise Access(404,'未找到接口')
        action=url.path[len(PREFIX):]
        user=self.server.auth(self.headers.get('Cookie',''))
        authorize(user,action=='membership')
        if self.command=='GET':
            if action=='options':
                return self.send(200,dict(**report.options(),admin=user.get('is_admin') is True))
            if action=='membership':
                uid=int(parse_qs(url.query).get('uid',['0'])[0])
                rev=teams.revision()
                records=teams.records(rev,uid,audit=True)
                for row in records:
                    row.pop('previous',None)
                return self.send(200,dict(revision=rev,records=records))
        elif self.command=='POST':
            if self.headers.get_content_type()!='application/json' or self.headers.get('Origin')!='https://ai.yingliangads.com':
                raise Access(403,'请从 AI 后台提交')
            size=int(self.headers.get('Content-Length','0'))
            if size<2 or size>131072:
                raise Access(400,'请求大小无效')
            body=json.loads(self.rfile.read(size))
            if not isinstance(body,dict):
                raise ValueError('请检查请求格式')
            if action=='membership':
                uid=int(body.get('uid',0))
                if uid<=0 or str(uid) not in report.edition()['users']:
                    raise ValueError('请选择有效剪辑师')
                teams.correct(uid,body.get('team'),body.get('effective',''),str(user['user_id']),
                              body.get('revision'),int(body.get('replaces') or 0))
                return self.send(200,dict(ok=True,revision=teams.revision()))
            if action in ('query','export'):
                if action=='export' and (not body.get('version') or 'revision' not in body):
                    raise ValueError('请先查询再导出')
                result=report.query(body)
                book=action=='export'
                payload=excel.render(result,body) if book else result
                log(action,result['version'],'cache' if result['cached'] else 'computed',
                    'rows',len(result['rows']),'ms',round((time.perf_counter()-started)*1000))
                return self.send(200,payload,'剪辑师与运营组统计-'+result['version']+'.xlsx' if book else '')
        raise Access(404,'未找到接口')

    def do_GET(self):
        try:
            self.route()
        except (BrokenPipeError,ConnectionResetError):
            pass
        except Access as exc:
            self.send(exc.code,dict(error=str(exc)))
        except (ValueError,TypeError,OverflowError) as exc:
            self.send(400,dict(error=str(exc)[:130] if isinstance(exc,ValueError) else '请检查查询条件'))
        except Exception as exc:
            log('query failed',type(exc).__name__,[(f.name,f.lineno) for f in traceback.extract_tb(exc.__traceback__)][-5:])
            self.send(503,dict(error='查询暂未完成，请稍后重试或缩小时间范围'))
    do_POST=do_GET


class Server(ThreadingHTTPServer):
    auth=staticmethod(authenticate)
    daemon_threads=False


if __name__=='__main__':
    with Server(('127.0.0.1',19143),Handler) as service:
        service.serve_forever()
