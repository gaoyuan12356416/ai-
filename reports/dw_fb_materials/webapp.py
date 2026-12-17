"""Loopback report endpoint; the directory containing data is never a web root."""
import json
import logging
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit, parse_qs

from access import authorize
import assets
from catalog import compact
from live import LiveGroup
import playback
from query import report

BASE = '/reports/dw-fb-materials/'
GROUP = LiveGroup()
LIMIT = threading.BoundedSemaphore(6)
STREAMS = threading.BoundedSemaphore(8)
LOG = logging.getLogger('dw-fb')


class Handler(BaseHTTPRequestHandler):
    server_version = 'Report'
    sys_version = ''

    def log_message(self, *args):
        pass

    def reply(self, code, body=b'', kind='text/plain; charset=utf-8', redirect=None):
        if isinstance(body,str):
            body = body.encode()
        self.send_response(code)
        self.send_header('Content-Type',kind)
        self.send_header('Content-Length',str(len(body)))
        self.send_header('Cache-Control','private, no-store, max-age=0')
        self.send_header('Vary','Cookie')
        self.send_header('Referrer-Policy','no-referrer')
        self.send_header('X-Content-Type-Options','nosniff')
        self.send_header('X-Frame-Options','DENY')
        self.send_header('X-Robots-Tag','noindex, nofollow, noarchive')
        self.send_header('Content-Security-Policy',"default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'; media-src 'self'; img-src data:; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        if redirect:
            self.send_header('Location',redirect)
        self.end_headers()
        if self.command!='HEAD':
            self.wfile.write(body)

    def dispatch(self):
        path = urlsplit(self.path).path
        ispage = path in (BASE[:-1],BASE,BASE+'index.html','/legacy/','/legacy/index.html')
        if not ispage and path not in (BASE+'data',BASE+'preview',BASE+'prepare',BASE+'asset-status',BASE+'download'):
            return self.reply(404)
        actor = {}
        code = authorize(self.headers.get('Cookie',''),membership=GROUP,actor=actor)
        if code==401 and ispage:
            return self.reply(302,redirect='/api/auth/feishu/login?next='+BASE+'#_')
        if code!=200:
            return self.reply(code,{401:'请先登录',403:'当前账号无权限访问该报表',503:'暂时无法核验权限，请稍后重试'}[code])
        if ispage and self.command in ('GET','HEAD'):
            if path!=BASE:
                return self.reply(302,redirect=BASE+'#_')
            html = Path(__file__).with_name('index.html').read_bytes()
            script = Path(__file__).with_name('board.js').read_bytes()
            return self.reply(200,html.replace(b'/*__SCRIPT__*/',script),'text/html; charset=utf-8')
        if path in (BASE+'preview',BASE+'download') and self.command in ('GET','HEAD'):
            if self.headers.get('Sec-Fetch-Site','same-origin') not in ('same-origin','none'):
                return self.reply(403)
            if not STREAMS.acquire(timeout=2):
                return self.reply(429,'视频读取繁忙，请稍后重试')
            try:
                aid = parse_qs(urlsplit(self.path).query).get('id',[''])[0]
                if path==BASE+'preview':
                    return playback.stream(self,aid,actor)
                from transfer import download
                return download(self,assets.ready(aid,actor))
            finally:
                STREAMS.release()
        if self.command!='POST' or ispage or path==BASE+'download':
            return self.reply(405)
        if (self.headers.get_content_type()!='application/json' or
                self.headers.get('Sec-Fetch-Site','same-origin') not in ('none','same-origin')):
            return self.reply(403)
        # Waiting for a Meta player must not consume the report search slots.
        limit = STREAMS if path==BASE+'preview' else LIMIT
        if not limit.acquire(timeout=3):
            if path==BASE+'preview':
                return self.reply(429,'视频读取繁忙，请稍后重试')
            return self.reply(503,'报表繁忙，请稍后重试')
        try:
            n=int(self.headers.get('Content-Length','0'))
            if not (0<n<=8192):
                return self.reply(400,'筛选条件无效')
            values=json.loads(self.rfile.read(n))
            if not isinstance(values,dict):
                return self.reply(400)
            if path==BASE+'preview':
                data=playback.open_preview(values,actor)
            elif path==BASE+'prepare':
                data=assets.prepare(values,actor)
            elif path==BASE+'asset-status':
                data=assets.status(str(values.get('id','')),actor)
            else:
                data=report(values)
            return self.reply(200,compact(data),'application/json; charset=utf-8')
        except (ValueError,TypeError,OverflowError):
            return self.reply(400,'请检查日期和编号格式')
        finally:
            limit.release()

    def handle_report(self):
        try:
            self.dispatch()
        except (ConnectionResetError, BrokenPipeError):
            pass
        except assets.AssetError as exc:
            self.reply(exc.status,str(exc))
        except Exception as exc:
            LOG.error("report unavailable %s",type(exc).__name__)
            self.reply(503,'报表准备中，请稍后刷新')

    do_GET=do_HEAD=do_POST=handle_report


if __name__=='__main__':
    logging.basicConfig(level=logging.INFO)
    import publisher
    http = ThreadingHTTPServer(('127.0.0.1',19372), Handler)
    publisher.start(GROUP)
    http.serve_forever()
