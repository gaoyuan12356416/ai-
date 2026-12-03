"""Loopback report endpoint using the existing AI backend session and navigation ACL."""
import json
import logging
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from features.gpu_offload.gateway import Denied, authenticated_actor, navigation_allowed, request
from features.social_analytics.report import ReportError
from .report import render


def authorize(cookie):
    if not cookie or len(cookie) > 16384:
        raise Denied(401, 'cookie_auth_required')
    auth = request(8787, '/api/auth/status', cookie=cookie, timeout=5, limit=256*1024)
    if auth.status != 200:
        raise Denied(auth.status if auth.status in (401,403) else 503, 'authentication_unavailable')
    actor = authenticated_actor(json.loads(auth.body))
    if actor['role'] != 'admin' and not actor['permissions'].get('social_analytics'):
        raise Denied(403, 'permission_denied')
    nav = json.loads(Path('/usr/share/nginx/html/navigation.json').read_text(encoding='utf-8'))
    if not navigation_allowed(actor, nav, 'socialAnalytics'):
        raise Denied(403, 'navigation_item_unavailable')
    return actor


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        try:
            target = urlsplit(self.path)
            if target.path != '/api/social-analytics/tt-landing':
                raise Denied(404, 'not_found')
            actor = authorize(self.headers.get('Cookie',''))
            result = render(actor, parse_qs(target.query, keep_blank_values=True, max_num_fields=720))
            status = 200
        except Denied as exc:
            status, result = exc.status, dict(error=exc.code)
        except ReportError as exc:
            status, result = exc.status, dict(message=str(exc))
        except ValueError:
            status, result = 400, dict(message='筛选参数无效')
        except Exception:
            logging.exception('TT landing report unavailable')
            status, result = 503, dict(message='中间页数据暂不可用，可刷新重试')
        body = json.dumps(result,ensure_ascii=False,separators=(',',':')).encode()
        self.send_response(status)
        self.send_header('Content-Type','application/json; charset=utf-8')
        self.send_header('Content-Length',str(len(body)))
        self.send_header('Cache-Control','private, no-store')
        self.send_header('Vary','Cookie')
        self.send_header('X-Content-Type-Options','nosniff')
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def log_message(self, fmt, *args):
        pass


if __name__ == '__main__':
    ThreadingHTTPServer(('127.0.0.1',18946), Handler).serve_forever()
