"""CPU-local, single-purpose principal for enrolling a new X account.

Only the trusted OS operator can request a link. The browser receives an
ordinary X PKCE URL, never a backend session or another account's credentials.
"""
from __future__ import annotations

import contextlib
import html
import json
import os
import re
import secrets
import socket
import socketserver
import stat
import struct
import tempfile
import threading
from pathlib import Path

TENANT = "system:x-enrollment"
ROLE = "x_enroll_only"
SOCKET_NAME = "x-enrollment.sock"
PREFIX = "xjoin1_"
HANDLE = re.compile(r"[A-Za-z0-9_]{1,15}")


def principal():
    return dict(tenant_key=TENANT, user_id="x-enrollment", role=ROLE,
                name="X 账号授权专用", email="")


def is_enrollment(raw_state):
    return bool(re.fullmatch(PREFIX + r"[A-Za-z0-9_-]{43}", raw_state or ""))


class Pending:
    """Unredeemed state is private to the owner process and expires on restart."""
    def __init__(self):
        self._lock = threading.Lock()
        self._states = {}

    def issue(self, service, handle):
        service.require_oauth_config()
        if not isinstance(handle, str) or not HANDLE.fullmatch(handle):
            raise service.ServiceError("invalid_request", "需要单个有效的 X 用户名", 400)
        handle = handle.lower()
        with contextlib.closing(service.db_connect()) as conn:
            if conn.execute("SELECT 1 FROM x_authorized_account WHERE username=? COLLATE NOCASE LIMIT 1",
                            (handle,)).fetchone():
                raise service.ServiceError("x_already_enrolled", "已登记账号请走原有授权流程", 409)
        state = PREFIX + secrets.token_urlsafe(32)
        verifier = secrets.token_urlsafe(64)
        now = service.now_epoch()
        expires = now + service.STATE_TTL_SECONDS
        record = dict(enrollment_target=handle, code_verifier=verifier,
                      redirect_uri=service.callback_url(), deadline=expires)
        with self._lock:
            self._states = {k: v for k, v in self._states.items()
                            if v["deadline"] > now and v["enrollment_target"] != handle}
            self._states[service.state_digest(state)] = record
        service.safe_record_event("authorization", "started", principal())
        return service.authorization_response(state, verifier, expires)

    def take(self, service, state):
        with self._lock:
            record = self._states.pop(service.state_digest(state), None)
        if not record or record["deadline"] <= service.now_epoch():
            raise service.ServiceError("invalid_request", "本次 X 账号授权已过期或已使用", 400)
        return record


pending = Pending()


@contextlib.contextmanager
def new_token(service, path, token):
    """Publish a private file only if absent, alongside the guarded DB insert."""
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".enroll-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as output:
            json.dump(token, output, ensure_ascii=False, separators=(",", ":"))
            output.flush()
            os.fsync(output.fileno())
        try:
            os.link(tmp, path)
        except FileExistsError:
            raise service.ServiceError("x_already_enrolled", "不可替换已有 X 账号", 409) from None
        try:
            yield
        except Exception:
            with contextlib.suppress(FileNotFoundError):
                if os.path.samefile(tmp, path):
                    path.unlink()
            raise
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp)


def issue_for_peer(service, peer_uid, request):
    if peer_uid != 0:
        return {"error": "local_operator_required"}
    if not isinstance(request, dict) or set(request) != {"username"}:
        return {"error": "invalid_request"}
    try:
        result = pending.issue(service, request["username"])
    except service.ServiceError as exc:
        return {"error": exc.code}
    return {k: result[k] for k in ("authorization_url", "expires_at")}


class LocalHandler(socketserver.StreamRequestHandler):
    timeout = 4

    def handle(self):
        try:
            creds = self.connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
            uid = struct.unpack("3i", creds)[1]
            raw = self.rfile.readline(128)
            if not raw.endswith(b"\n"):
                return
            response = issue_for_peer(self.server.owner, uid, json.loads(raw))
        except (ValueError, OSError):
            response = {"error": "invalid_request"}
        except Exception:
            response = {"error": "x_accounts_unavailable"}
        with contextlib.suppress(OSError):
            self.wfile.write(json.dumps(response).encode() + b"\n")


def start_local_issuer(service):
    path = Path(service.DATA_DIR) / SOCKET_NAME
    if path.exists():
        if not stat.S_ISSOCK(path.lstat().st_mode):
            raise OSError("Enrollment socket path in use")
        path.unlink()
    server = socketserver.UnixStreamServer(str(path), LocalHandler)
    try:
        path.chmod(0o600)
        server.owner = service
        threading.Thread(target=server.serve_forever, name="x-enrollment", daemon=True).start()
        return server
    except Exception:
        server.server_close()
        raise


def result_page(handler, outcome):
    # A dedicated registration never returns the browser to a private account list.
    messages = {"ok": "X 账号授权成功。已保存到 AI 后台，未开启发布。",
                "x_enrollment_mismatch": "登录的 X 用户名与指定账号不符，未保存授权。",
                "x_already_enrolled": "该账号已有记录，未覆盖已有授权。",
                "oauth_denied": "已取消本次 X 授权。",
                "invalid_request": "授权请求已失效或已使用。请核对后台回执。"}
    message = messages.get(outcome, "未能确认授权结果，请核对后台回执。")
    nonce = secrets.token_hex(16)
    body = ('<!doctype html><html lang="zh-CN"><meta charset="utf-8">'
            '<title>X 账号授权结果</title><script nonce="' + nonce +
            '">history.replaceState(null,"",location.pathname)</script>'
            '<h2>' + html.escape(message) + '</h2><p>可以关闭此页面。</p></html>').encode()
    handler.send_response(200)
    handler.send_header("Content-Type", "text/html; charset=utf-8")
    handler.send_header("Content-Length", str(len(body)))
    handler.send_header("Cache-Control", "no-store")
    handler.send_header("Referrer-Policy", "no-referrer")
    handler.send_header("Content-Security-Policy",
                        "default-src 'none'; frame-ancestors 'none'; script-src 'nonce-" + nonce + "'")
    handler.end_headers()
    handler.wfile.write(body)
