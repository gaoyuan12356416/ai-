"""Use the production Feishu Cookie/module gate before calling the OAuth sidecar."""
import json
import re
import secrets
from http.cookies import SimpleCookie
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

COOKIE = "__Host-yl_tt_accounts_oauth"
TOKEN_FILE = Path("/etc/tt-accounts-internal.token")


class ClientError(Exception):
    def __init__(self, status, payload):
        self.status, self.payload = status, payload


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def call(action, payload):
    try:
        token = TOKEN_FILE.read_text().strip()
        if not token:
            raise OSError("missing token")
        request = Request("http://127.0.0.1:18981/internal/" + action,
                          data=json.dumps(payload).encode(),
                          headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"})
        with build_opener(ProxyHandler({}), NoRedirect()).open(request, timeout=65) as response:
            return json.loads(response.read(1024 * 1024))
    except HTTPError as exc:
        try:
            payload = json.loads(exc.read(65536))
        except (ValueError, OSError):
            payload = {"error": "service_unavailable", "message": "TT 账号服务暂不可用。"}
        finally:
            exc.close()
        raise ClientError(exc.code if exc.code in {400, 403, 404, 409, 429, 502, 503} else 503, payload) from None
    except (URLError, OSError, ValueError):
        raise ClientError(503, {"error": "service_unavailable", "message": "TT 账号服务暂不可用，请稍后重试。"}) from None


def dispatch(handler, parsed, app):
    respond = app["json_response"]
    if not handler._require_cookie_module("tt_accounts"):
        return
    session = handler._session() or {}
    if not session.get("user_id") or not session.get("tenant_key") or session.get("auth_type") == "api_token":
        return respond(handler, 403, {"error": "cookie_auth_required"}, no_store=True)
    actor = {key: str(session.get(key) or "") for key in ("user_id", "tenant_key", "name")}
    if parsed.path.startswith("/api/tt-accounts/manual/") and not handler._require_cookie_navigation_item("ttManualPublish"):
        return
    if parsed.path.startswith("/api/tt-accounts/manual/") and parsed.path != "/api/tt-accounts/manual/authorize":
        from .manual_web import dispatch as manual_dispatch
        return manual_dispatch(handler, parsed, app, session, actor)
    headers = {}
    payload = {"actor": actor}
    action = ""
    if handler.command == "GET":
        action = {"/api/tt-accounts": "accounts", "/api/tt-accounts/config": "config"}.get(parsed.path, "")
    elif handler.command == "POST":
        if not handler._require_same_origin_json():
            return
        # Do not accept actor/owner identity from client-supplied JSON.
        if parsed.path in ("/api/tt-accounts/authorize", "/api/tt-accounts/direct-post/authorize", "/api/tt-accounts/manual/authorize"):
            action = "direct-post-authorize" if "/direct-post/" in parsed.path else "authorize"
            if parsed.path == "/api/tt-accounts/manual/authorize":
                payload["from_manual"] = True
            cookie = SimpleCookie(handler.headers.get("Cookie", ""))
            binding = cookie[COOKIE].value if COOKIE in cookie else ""
            if not re.fullmatch(r"[A-Za-z0-9_-]{32,100}", binding):
                binding = secrets.token_urlsafe(32)
            payload["binding"] = binding
            headers["Set-Cookie"] = COOKIE + "=" + binding + "; Path=/; HttpOnly; Secure; SameSite=Lax; Max-Age=600"
        else:
            match = re.fullmatch(r"/api/tt-accounts/(tt_[a-f0-9]{24})/(verify|disconnect)", parsed.path)
            if match:
                payload["account_id"], action = match.groups()
            else:
                match = re.fullmatch(r"/api/tt-accounts/direct-post/(dp_[a-f0-9]{24})/(verify|disconnect)", parsed.path)
                if match:
                    payload["account_id"], operation = match.groups()
                    action = "direct-post-" + operation
    if not action:
        return respond(handler, 404, {"error": "not_found"}, no_store=True)
    try:
        result = call(action, payload)
        if handler.command == "POST":
            app["append_audit_log"](session, "tt_account_" + action, "tt_account", payload.get("account_id", "pending"), {})
        return respond(handler, 200, result, no_store=True, extra_headers=headers)
    except ClientError as exc:
        return respond(handler, exc.status, exc.payload, no_store=True)
