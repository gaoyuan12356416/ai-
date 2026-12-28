"""Loopback-only NetShort API. Accept only the existing Feishu session cookie."""
import http.client
import json
import os
import signal
import threading
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from .service import Service, Problem, ProviderError, require
from .insights import Download

ORIGIN = "https://ai.yingliangads.com"
PREFIX = "/api/netshort/"


def authenticate(cookie):
    require(cookie, "请先登录后台", 401)
    try:
        with closing(http.client.HTTPConnection("127.0.0.1", 8787, timeout=5)) as conn:
            conn.request("GET", "/api/ui/topbar", headers={"Cookie": cookie})
            response = conn.getresponse()
            require(response.status not in (401, 403), "请先登录后台", 401)
            require(response.status == 200, "登录服务暂时不可用", 503)
            data = json.loads(response.read())
    except (OSError, ValueError, http.client.HTTPException):
        raise Problem(503, "登录服务暂时不可用") from None
    user = data.get("user") if isinstance(data, dict) else None
    require(isinstance(user, dict) and data.get("authenticated") is True and user.get("user_id"),
            "请先登录后台", 401)
    return user


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def request_json(self, post):
        url = urlsplit(self.path)
        if self.path == "/health" and not post:
            return {"service": "netshort", "ready": True}
        require(url.path.startswith(PREFIX), "未找到接口", 404)
        route = url.path[len(PREFIX):]
        user = self.server.auth(self.headers.get("Cookie", ""))
        query = parse_qs(url.query, max_num_fields=20)
        require(all(len(v) == 1 for v in query.values()), "查询参数重复")
        body = None
        if post:
            origin = self.headers.get("Origin")
            require(origin == ORIGIN if origin is not None else
                    self.headers.get("Referer", "").startswith(ORIGIN + "/"), "请从后台页面提交", 403)
            require(self.headers.get_content_type() == "application/json", "请提交 JSON 数据", 415)
            size = int(self.headers.get("Content-Length", 0))
            require(0 < size <= 16384, "请求大小无效", 413)
            body = json.loads(self.rfile.read(size).decode("utf-8"))
            require(isinstance(body, dict), "请求格式有误")
        return self.server.service.handle(user, route, {k: v[0] for k, v in query.items()}, body)

    def serve(self, post):
        try:
            status, result = 200, self.request_json(post)
        except Problem as exc:
            status, result = exc.status, {"error": str(exc)}
        except ProviderError as exc:
            status = 429 if exc.code == 429 else 400 if exc.code in (400, 210406) else 502
            result = {"error": str(exc), "code": exc.code, "traceId": exc.trace_id, "retryAfter": exc.retry_after}
        except (ValueError, RecursionError, UnicodeError):
            status, result = 400, {"error": "参数或数据格式不正确"}
        except Exception as exc:
            print("NetShort request failed", type(exc).__name__, flush=True)
            status, result = 500, {"error": "服务处理异常，请查看原请求记录"}
        if isinstance(result, Download):
            return self.send_download(result)
        data = json.dumps(result, ensure_ascii=False, allow_nan=False).encode()
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "private, no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            if status == 429 and result.get("retryAfter") is not None:
                self.send_header("Retry-After", str(result["retryAfter"]))
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        except OSError:
            pass

    def send_download(self, result):
        try:
            self.send_response(200)
            self.send_header("Content-Type", result.content_type)
            self.send_header("Content-Disposition", 'attachment; filename="' + result.filename + '"')
            self.send_header("Cache-Control", "private, no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            if result.size is not None:
                self.send_header("Content-Length", str(result.size))
            self.end_headers()
            for chunk in result.chunks:
                self.wfile.write(chunk)
        except OSError:
            self.close_connection = True
        finally:
            if result.close:
                result.close()

    def do_GET(self):
        self.serve(False)

    def do_POST(self):
        self.serve(True)


class Server(ThreadingHTTPServer):
    daemon_threads = False  # A graceful stop waits for in-flight link creation receipts.
    auth = staticmethod(authenticate)

    def handle_error(self, request, client_address):
        print("NetShort request interrupted", flush=True)


def main():
    os.umask(0o077)
    with Server(("127.0.0.1", 19091), Handler) as server:
        service = server.service = Service(os.environ.get("NETSHORT_DATA", "/mnt/data-disk/netshort/data"), os.environ)
        def stop(*_):
            service.stop.set()
            threading.Thread(target=server.shutdown, daemon=True).start()
        signal.signal(signal.SIGTERM, stop)
        signal.signal(signal.SIGINT, stop)
        threading.Thread(target=service.scheduled, name="netshort-hourly", daemon=True).start()
        print("NetShort ready", service.environment, flush=True)
        server.serve_forever()


if __name__ == "__main__":
    main()
