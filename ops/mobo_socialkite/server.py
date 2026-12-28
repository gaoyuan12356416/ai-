import hmac
import json
import os
import signal
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from gateway import ACTIONS, Invalid, Upstream, configured

PREFIX = '/api/mobo/v1/'


def parse_object(pairs):
    if len(pairs) != len(dict(pairs)):
        raise Invalid('重复的 JSON 参数')
    return dict(pairs)


class Handler(BaseHTTPRequestHandler):
    server_version = 'MoboGateway'
    sys_version = ''

    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path == '/health':
            self.reply(200, {'code': 200, 'service': 'mobo-socialkite', 'version': self.server.version})
        else:
            self.reply(405, {'code': 405, 'message': 'POST JSON only', 'data': None})

    def reply(self, status, result):
        raw = json.dumps(result, ensure_ascii=False, allow_nan=False, separators=(',', ':')).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(raw)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(raw)

    def process(self, action):
        auth = self.headers.get_all('Authorization', [])
        if len(auth) != 1 or not hmac.compare_digest(auth[0].encode(), self.server.auth):
            return 401, dict(code=401, message='需要有效的 SocialKite Bearer Token', data=None)
        if not action:
            return 404, dict(code=404, message='接口不存在', data=None)
        if self.headers.get_content_type() != 'application/json':
            return 415, dict(code=415, message='只接受 application/json', data=None)
        lengths = self.headers.get_all('Content-Length', [])
        if self.headers.get('Transfer-Encoding') or len(lengths) != 1 or not lengths[0].isdigit():
            raise Invalid('请求体长度无效')
        n = int(lengths[0])
        if not 0 < n <= 32768:
            raise Invalid('JSON 长度无效')
        body = json.loads(self.rfile.read(n).decode('utf8'), object_pairs_hook=parse_object)
        return self.server.gateway.dispatch(action, body)

    def do_POST(self):
        start = time.monotonic()
        action = self.path[len(PREFIX):] if self.path.startswith(PREFIX) else ''
        if action not in ACTIONS:
            action = ''
        try:
            status, result = self.process(action)
        except Invalid as exc:
            status, result = 400, dict(code=400, message=str(exc), data=None)
        except (ValueError, RecursionError):
            status, result = 400, dict(code=400, message='无效的 JSON 参数', data=None)
        except Upstream:
            status, result = 502, dict(code=502, message='Mobo 查询失败或分页不完整，请稍后重试', data=None)
        except Exception as exc:
            print('internal_error type='+type(exc).__name__, flush=True)
            status, result = 503, dict(code=503, message='网关暂不可用，请保留相同业务标识', data=None)
        result.setdefault('reqid', uuid.uuid4().hex)
        print(json.dumps(dict(action=action or 'invalid', status=status, reqid=result['reqid'],
                              state=result.get('state'), reused=result.get('reused'),
                              ms=int(1000*(time.monotonic()-start)))), flush=True)
        try:
            self.reply(status, result)
        except (ConnectionError, TimeoutError):
            pass


class Server(ThreadingHTTPServer):
    daemon_threads = False
    block_on_close = True
    request_queue_size = 16

    def get_request(self):
        sock, addr = super().get_request()
        sock.settimeout(20)
        return sock, addr

    def handle_error(self, request, client_address):
        print('gateway_request_error', flush=True)


def main():
    import fcntl
    directory = Path(os.environ['GATEWAY_DATA'])
    inst, token = os.environ.pop('MOBOREELS_INSTITUTION_USER_ID'), os.environ.pop('MOBOREELS_TOKEN')
    partner = os.environ.pop('SOCIALKITE_TOKEN')
    if not inst or not token or len(partner) < 40 or token == partner:
        raise RuntimeError('Invalid credential configuration')
    with (directory/'server.lock').open('a') as lock, Server(('127.0.0.1', 8875), Handler) as srv:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        srv.auth = ('Bearer '+partner).encode()
        srv.version = Path('VERSION').read_text().strip()
        srv.gateway = configured(directory, inst, token, Path('/run/mobo-socialkite-history/index').read_text().splitlines())
        signal.signal(signal.SIGTERM, lambda *_: threading.Thread(target=srv.shutdown).start())
        srv.serve_forever(poll_interval=0.25)


if __name__ == '__main__':
    main()
