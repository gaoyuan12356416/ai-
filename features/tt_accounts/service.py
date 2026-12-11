"""TikTok for Business account OAuth. Credentials never leave this sidecar."""
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import threading
import time
from contextlib import contextmanager
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlencode, urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from cryptography.fernet import Fernet
from .errors import AccountsError

COOKIE = "__Host-yl_tt_accounts_oauth"
CALLBACK = "/tt-oauth/callback"
PAGE = "/tt-accounts.html"
API_ROOT = "https://business-api.tiktok.com/open_api/v1.3/"


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def actor_identity(actor):
    actor = actor if isinstance(actor, dict) else {}
    tenant, user = str(actor.get("tenant_key") or ""), str(actor.get("user_id") or "")
    if not tenant or not user or max(len(tenant), len(user)) > 255:
        raise AccountsError("cookie_auth_required", "请先使用飞书登录 AI 后台。", 403)
    return tenant, user


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class TikTokClient:
    def call(self, endpoint, body=None, token=None, params=None):
        if endpoint not in {"tt_user/oauth2/token/", "tt_user/oauth2/refresh_token/",
                            "tt_user/oauth2/revoke/", "business/get/", "business/video/settings/",
                            "business/video/publish/", "business/publish/status/"}:
            raise AccountsError("endpoint_unavailable", "该操作未开放。", 403)
        headers = {"Accept": "application/json", "Content-Type": "application/json"}
        if token:
            headers["Access-Token"] = token
        url = API_ROOT + endpoint + ("?" + urlencode(params) if params else "")
        req = Request(url, data=json.dumps(body).encode() if body is not None else None, headers=headers)
        try:
            with build_opener(ProxyHandler({}), NoRedirect()).open(req, timeout=20) as response:
                raw = response.read(1024 * 1024 + 1)
                if len(raw) > 1024 * 1024:
                    raise ValueError("oversize")
                result = json.loads(raw)
        except (HTTPError, URLError, TimeoutError, ValueError, OSError):
            raise AccountsError("tiktok_connection_error", "暂时无法连接 TikTok，请稍后重试。", 502) from None
        if not isinstance(result, dict) or "code" not in result:
            raise AccountsError("tiktok_connection_error", "TikTok 返回了无法识别的响应。", 502)
        rid = re.sub(r"[^0-9A-Za-z_-]", "", str(result.get("request_id", "")))[:160]
        if result["code"] != 0:
            code = re.sub(r"[^0-9A-Za-z_-]", "", str(result["code"]))[:32]
            raise AccountsError("tiktok_api_error", "TikTok 返回错误 " + code + "，请联系管理员核对请求编号。", 502, rid, code)
        data = result.get("data") or {}
        if not isinstance(data, dict):
            raise AccountsError("tiktok_connection_error", "TikTok 返回了无法识别的数据。", 502, rid)
        return data


class AccountsApp:
    def __init__(self, env=None, client=None):
        env = os.environ if env is None else env
        self.client_id = env["TT_ACCOUNTS_CLIENT_ID"]
        self.client_secret = env["TT_ACCOUNTS_CLIENT_SECRET"]
        self.internal_token = env["TT_ACCOUNTS_INTERNAL_TOKEN"]
        self.publisher_token = env.get("TT_ACCOUNTS_PUBLISHER_TOKEN", "")
        self.auth_url = env["TT_ACCOUNTS_AUTHORIZATION_URL"]
        self.redirect_uri = env["TT_ACCOUNTS_REDIRECT_URI"]
        self.version = env.get("TT_ACCOUNTS_VERSION", "development")
        self.client = client or TikTokClient()
        self.cipher = Fernet(env["TT_ACCOUNTS_ENCRYPTION_KEY"].encode())
        self.root = Path(env["TT_ACCOUNTS_DATA_DIR"])
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.db_path = self.root / "accounts.sqlite3"
        self.lock_guard, self.locks = threading.Lock(), {}
        auth = urlsplit(self.auth_url)
        query = parse_qs(auth.query)
        if (not self.internal_token or not self.client_secret or auth.scheme != "https" or
                auth.netloc != "www.tiktok.com" or auth.path.rstrip("/") != "/v2/auth/authorize" or
                auth.fragment or query.get("client_key") != [self.client_id] or
                query.get("redirect_uri") != [self.redirect_uri] or
                self.redirect_uri != "https://ai.yingliangads.com" + CALLBACK):
            raise ValueError("Invalid TikTok production OAuth configuration")
        self.scopes = query.get("scope", [""])[0].split(",")
        with self.db() as db:
            db.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS accounts (
                    id TEXT PRIMARY KEY, client_id TEXT NOT NULL, open_id TEXT NOT NULL,
                    tenant_key TEXT NOT NULL, user_id TEXT NOT NULL, owner_name TEXT NOT NULL,
                    display_name TEXT NOT NULL DEFAULT '', username TEXT NOT NULL DEFAULT '',
                    token TEXT, scopes TEXT NOT NULL DEFAULT '[]', access_expires REAL NOT NULL,
                    refresh_expires REAL NOT NULL, refresh_available INTEGER NOT NULL,
                    first_authorized REAL NOT NULL, last_authorized REAL NOT NULL,
                    updated REAL NOT NULL, verified REAL NOT NULL DEFAULT 0,
                    last_error TEXT NOT NULL DEFAULT '', request_id TEXT NOT NULL DEFAULT '',
                    settings TEXT NOT NULL DEFAULT '{}', disconnected REAL NOT NULL DEFAULT 0,
                    UNIQUE(client_id, open_id));
                CREATE INDEX IF NOT EXISTS accounts_owner ON accounts(tenant_key,user_id);
                CREATE TABLE IF NOT EXISTS oauth_states (
                    id TEXT PRIMARY KEY, binding TEXT NOT NULL, tenant_key TEXT NOT NULL,
                    user_id TEXT NOT NULL, owner_name TEXT NOT NULL, expires REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY, account_id TEXT NOT NULL, event TEXT NOT NULL,
                    tenant_key TEXT NOT NULL, user_id TEXT NOT NULL,
                    detail TEXT NOT NULL, created REAL NOT NULL);
            """)
        if os.name != "nt":
            os.chmod(self.db_path, 0o600)
        from .channel_bridge import ChannelBridge
        self.channels = ChannelBridge(self)
        from .direct_post import DirectPost
        self.direct_post = DirectPost(self, env)
        from .manual import ManualPublishing
        self.manual = ManualPublishing(self)

    @contextmanager
    def db(self):
        db = sqlite3.connect(self.db_path, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            yield db
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    def lock(self, key):
        with self.lock_guard:
            return self.locks.setdefault(key, threading.RLock())

    def event(self, db, aid, event, actor, detail=""):
        db.execute("INSERT INTO events(account_id,event,tenant_key,user_id,detail,created) VALUES(?,?,?,?,?,?)",
                   (aid, event, *actor_identity(actor), detail, time.time()))

    def config(self):
        return {"configured": True, "oauth_app_name": "盈量ai后台", "client_id": self.client_id,
                "callback_url": self.redirect_uri, "scopes": self.scopes, "version": self.version,
                "direct_post_configured": self.direct_post.configured}

    def authorize(self, actor, binding, *, direct_post=False, from_manual=False):
        if direct_post:
            self.direct_post.require_config()
        tenant, user = actor_identity(actor)
        if not re.fullmatch(r"[A-Za-z0-9_-]{32,100}", str(binding)):
            raise AccountsError("invalid_request", "授权会话无效，请刷新页面。")
        prefix = "tta_dp." if direct_post else "tta_m." if from_manual else "tta_"
        state = prefix + secrets.token_urlsafe(32)
        with self.db() as db:
            db.execute("DELETE FROM oauth_states WHERE expires < ?", (time.time(),))
            db.execute("INSERT INTO oauth_states VALUES(?,?,?,?,?,?)",
                       (digest(state), digest(binding), tenant, user, str(actor.get("name") or "")[:160], time.time() + 600))
        if direct_post:
            return self.direct_post.authorization(state)
        parsed = urlsplit(self.auth_url)
        query = parse_qs(parsed.query)
        query.update(state=[state], disable_auto_auth=["1"])
        return {"authorization_url": urlunsplit((parsed.scheme, parsed.netloc, parsed.path,
                urlencode(query, doseq=True), "")), "callback_url": self.redirect_uri}

    def consume_state(self, state, binding):
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM oauth_states WHERE id=?", (digest(state),)).fetchone()
            if not row or row["expires"] < time.time() or not hmac.compare_digest(row["binding"], digest(binding)):
                raise AccountsError("invalid_state", "授权链接已过期或浏览器会话不匹配，请重新发起授权。")
            db.execute("DELETE FROM oauth_states WHERE id=?", (digest(state),))
        return dict(row)

    def callback(self, params, binding):
        if any(len(params.get(key, [])) > 1 for key in ("state", "code", "auth_code", "error")):
            raise AccountsError("invalid_state", "授权回调参数无效。")
        actor = self.consume_state(params.get("state", [""])[0], binding)
        if params.get("error"):
            return "declined"
        code = params.get("auth_code", params.get("code", [""]))[0]
        if (not code or len(code) > 4096 or
                (params.get("auth_code") and params.get("code") and params["auth_code"] != params["code"])):
            raise AccountsError("invalid_auth_code", "TikTok 未返回有效的授权码，请重新授权。")
        if params["state"][0].startswith("tta_dp."):
            return self.direct_post.complete(actor, code)
        grant = self.client.call("tt_user/oauth2/token/", body={"client_id": self.client_id,
            "client_secret": self.client_secret, "grant_type": "authorization_code",
            "auth_code": code, "redirect_uri": self.redirect_uri})
        if not grant.get("open_id") or not grant.get("access_token"):
            raise AccountsError("invalid_token_response", "TikTok 返回的授权信息不完整。", 502)
        aid = "tt_" + secrets.token_hex(12)
        now = time.time()
        token = self.cipher.encrypt(json.dumps(grant).encode()).decode()
        scopes = self.grant_scopes(grant)
        access_expires = now + self.duration(grant, "expires_in", 86400)
        refresh_expires = now + self.duration(grant, "refresh_token_expires_in", 0) if grant.get("refresh_token_expires_in") else 0
        with self.lock("openid:" + str(grant["open_id"])):
            with self.db() as db:
                existing = db.execute("SELECT id FROM accounts WHERE client_id=? AND open_id=?",
                                      (self.client_id, grant["open_id"])).fetchone()
                if existing:
                    aid = existing["id"]
            with self.lock(aid):
                with self.db() as db:
                    db.execute("BEGIN IMMEDIATE")
                    old = db.execute("SELECT * FROM accounts WHERE id=?", (aid,)).fetchone()
                    if old and (old["tenant_key"], old["user_id"]) != actor_identity(actor):
                        self.event(db, aid, "ownership_transferred_from", dict(old))
                        self.event(db, aid, "ownership_transferred_to", actor)
                    db.execute("""INSERT INTO accounts(id,client_id,open_id,tenant_key,user_id,owner_name,
                        token,scopes,access_expires,refresh_expires,refresh_available,first_authorized,last_authorized,updated)
                        VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET
                        tenant_key=excluded.tenant_key,user_id=excluded.user_id,owner_name=excluded.owner_name,
                        token=excluded.token,scopes=excluded.scopes,access_expires=excluded.access_expires,
                        refresh_expires=excluded.refresh_expires,refresh_available=excluded.refresh_available,
                        last_authorized=excluded.last_authorized,updated=excluded.updated,disconnected=0,
                        last_error='',request_id='',verified=0,settings='{}'""",
                        (aid, self.client_id, str(grant["open_id"]), *actor_identity(actor), actor["owner_name"],
                         token, json.dumps(scopes), access_expires, refresh_expires, int(bool(grant.get("refresh_token"))), now, now, now))
                    self.event(db, aid, "authorized", actor)
        # Save the grant before optional profile/settings reads. Their failure must
        # not discard an otherwise successful authorization.
        try:
            self.verify(actor, aid, collect_followers=True)
        except AccountsError:
            pass
        return "success"

    @staticmethod
    def duration(grant, key, default):
        try:
            return max(0, int(grant.get(key, default)))
        except (ValueError, TypeError):
            raise AccountsError("invalid_token_response", "TikTok 返回了无效的授权有效期。", 502) from None

    @staticmethod
    def grant_scopes(grant):
        value = grant.get("scope", "")
        return sorted({str(s).strip() for s in (value if isinstance(value, list) else str(value).split(",")) if str(s).strip()})

    def account(self, actor, aid):
        with self.db() as db:
            row = db.execute("SELECT * FROM accounts WHERE id=? AND tenant_key=? AND user_id=? AND client_id=?",
                             (aid, *actor_identity(actor), self.client_id)).fetchone()
        if not row:
            raise AccountsError("account_not_found", "该账号不存在或不属于当前后台用户。", 404)
        return dict(row)

    @staticmethod
    def public(row):
        scopes = json.loads(row["scopes"])
        status = ("disconnected" if row["disconnected"] else "error" if row["last_error"] else
                  "scope_missing" if "video.publish" not in scopes else
                  "expired" if row["access_expires"] <= time.time() else "active")
        return {"id": row["id"], "display_name": row["display_name"] or "已连接 TikTok 账号",
                "username": row["username"], "status": status, "scopes": scopes,
                "access_expires_at": row["access_expires"], "refresh_expires_at": row["refresh_expires"],
                "refresh_available": bool(row["refresh_available"]), "first_authorized_at": row["first_authorized"],
                "last_authorized_at": row["last_authorized"], "updated_at": row["updated"],
                "last_verified_at": row["verified"], "last_error": row["last_error"],
                "request_id": row["request_id"], "disconnected_at": row["disconnected"]}

    def accounts(self, actor):
        with self.db() as db:
            rows = db.execute("SELECT * FROM accounts WHERE tenant_key=? AND user_id=? AND client_id=? ORDER BY last_authorized DESC",
                              (*actor_identity(actor), self.client_id)).fetchall()
        return {"items": [self.public(row) for row in rows]}

    def usable_grant(self, row):
        if not row["token"] or row["disconnected"]:
            raise AccountsError("reauth_required", "请重新登录并授权此 TikTok 账号。", 409)
        grant = json.loads(self.cipher.decrypt(row["token"].encode()))
        if row["access_expires"] >= time.time() + 120:
            return grant
        if not grant.get("refresh_token") or (row["refresh_expires"] and row["refresh_expires"] < time.time()):
            raise AccountsError("reauth_required", "授权已过期，请重新登录并授权此 TikTok 账号。", 409)
        new = self.client.call("tt_user/oauth2/refresh_token/", body={"client_id": self.client_id,
            "client_secret": self.client_secret, "grant_type": "refresh_token", "refresh_token": grant["refresh_token"]})
        if new.get("open_id") != row["open_id"] or not new.get("access_token"):
            raise AccountsError("identity_mismatch", "TikTok 返回的账号身份不匹配，请重新授权。", 502)
        grant.update(new)
        now = time.time()
        expiry = now + self.duration(new, "refresh_token_expires_in", 0) if new.get("refresh_token_expires_in") else row["refresh_expires"]
        with self.db() as db:
            db.execute("UPDATE accounts SET token=?,scopes=?,access_expires=?,refresh_expires=?,refresh_available=?,updated=? WHERE id=?",
                       (self.cipher.encrypt(json.dumps(grant).encode()).decode(), json.dumps(self.grant_scopes(grant)),
                        now + self.duration(new, "expires_in", 86400), expiry, int(bool(grant.get("refresh_token"))), now, row["id"]))
        return grant

    def verify(self, actor, aid, *, collect_followers=False):
        with self.lock(aid):
            row = self.account(actor, aid)
            follower_username = ""
            try:
                grant = self.usable_grant(row)
                scopes = self.grant_scopes(grant)
                fields = ["display_name"] + (["username"] if "user.info.username" in scopes else [])
                profile = self.client.call("business/get/", token=grant["access_token"],
                    params={"business_id": row["open_id"], "fields": json.dumps(fields)})
                if collect_followers:
                    follower_username = str(profile.get("username") or "")
                with self.db() as db:
                    db.execute("UPDATE accounts SET display_name=?,username=?,updated=? WHERE id=?",
                               (str(profile.get("display_name") or "已连接 TikTok 账号")[:160],
                                str(profile.get("username") or "")[:100], time.time(), aid))
                settings = {}
                if "video.publish" in scopes:
                    result = self.client.call("business/video/settings/", token=grant["access_token"], params={"business_id": row["open_id"]})
                    settings = {k: result[k] for k in ("comment_disabled", "duet_disabled", "stitch_disabled", "max_video_post_duration_sec") if k in result}
                with self.db() as db:
                    db.execute("UPDATE accounts SET settings=?,verified=?,last_error='',request_id='',updated=? WHERE id=?",
                               (json.dumps(settings), time.time(), time.time(), aid))
                    self.event(db, aid, "verified", actor)
            except AccountsError as exc:
                with self.db() as db:
                    db.execute("UPDATE accounts SET last_error=?,request_id=?,verified=?,updated=? WHERE id=?",
                               (exc.code, exc.request_id, time.time(), time.time(), aid))
                if follower_username:
                    self.notify_channels(actor["tenant_key"], follower_username)
                raise
        self.notify_channels(actor["tenant_key"], follower_username)
        return {"item": self.public(self.account(actor, aid))}

    def notify_channels(self, tenant, follower_username=""):
        if not self.publisher_token:
            return
        def notify():
            try:
                req = Request("http://127.0.0.1:18920/internal/tt-authorization-refresh",
                              data=json.dumps({"tenant": tenant, "follower_username": follower_username}).encode(),
                              headers={"Authorization": "Bearer " + self.publisher_token, "Content-Type": "application/json"})
                with build_opener(ProxyHandler({}), NoRedirect()).open(req, timeout=5) as response:
                    response.read(1024)
            except (OSError, ValueError):
                pass  # Channel refresh retries matching; a notification cannot discard a valid grant.
        threading.Thread(target=notify, daemon=True).start()

    def disconnect(self, actor, aid):
        with self.lock(aid):
            row = self.account(actor, aid)
            if not row["disconnected"]:
                grant = self.usable_grant(row)
                self.client.call("tt_user/oauth2/revoke/", body={"client_id": self.client_id,
                    "client_secret": self.client_secret, "access_token": grant["access_token"]})
                with self.db() as db:
                    db.execute("UPDATE accounts SET token=NULL,scopes='[]',access_expires=0,refresh_expires=0,refresh_available=0,disconnected=?,updated=?,last_error='',request_id='' WHERE id=?",
                               (time.time(), time.time(), aid))
                    self.event(db, aid, "disconnected", actor)
        return {"item": self.public(self.account(actor, aid))}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass  # OAuth codes, cookies and account grants must not enter request logs.

    def send_json(self, status, payload):
        raw = json.dumps(payload, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        parsed = urlsplit(self.path)
        if parsed.path == "/health":
            return self.send_json(200, {"ok": True, "version": self.server.app.version})
        if parsed.path not in (CALLBACK, CALLBACK + "/"):
            return self.send_json(404, {"error": "not_found"})
        try:
            cookies = SimpleCookie(self.headers.get("Cookie", ""))
            binding = cookies[COOKIE].value if COOKIE in cookies else ""
            result = self.server.app.callback(parse_qs(parsed.query, keep_blank_values=True), binding)
            query = {"oauth": result}
        except AccountsError as exc:
            query = {"oauth": "error", "reason": exc.code}
        except Exception:
            query = {"oauth": "error", "reason": "service_unavailable"}
        self.send_response(303)
        state = parse_qs(parsed.query).get("state", [""])[0]
        destination = "/tt-manual-publish.html" if state.startswith("tta_m.") else PAGE
        self.send_header("Location", destination + "?" + urlencode(query))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_POST(self):
        path = urlsplit(self.path).path
        channel_request = path.startswith("/internal/channels/")
        token = self.server.app.publisher_token if channel_request else self.server.app.internal_token
        if not token or not hmac.compare_digest(self.headers.get("Authorization", ""), "Bearer " + token):
            return self.send_json(403, {"error": "internal_auth_required"})
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length < 2 or length > 16384:
                raise AccountsError("invalid_request", "请求长度不正确。")
            body = json.loads(self.rfile.read(length))
            if not isinstance(body, dict):
                raise AccountsError("invalid_request", "请求必须是 JSON 对象。")
            if channel_request:
                return self.send_json(200, self.server.app.channels.dispatch(path, body))
            actor = body.get("actor", {})
            actor_identity(actor)
            path = urlsplit(self.path).path
            if path.startswith("/internal/manual/"):
                result = self.server.app.manual.dispatch(path.rsplit("/", 1)[-1], actor, body)
            elif path == "/internal/config":
                result = self.server.app.config()
            elif path == "/internal/accounts":
                result = self.server.app.accounts(actor)
                result["direct_post_items"] = self.server.app.direct_post.list_accounts(actor)
            elif path in ("/internal/authorize", "/internal/direct-post-authorize"):
                result = self.server.app.authorize(actor, body.get("binding", ""),
                                                   direct_post=path == "/internal/direct-post-authorize",
                                                   from_manual=body.get("from_manual") is True)
            elif path in ("/internal/direct-post-verify", "/internal/direct-post-disconnect"):
                method = self.server.app.direct_post.verify if path.endswith("-verify") else self.server.app.direct_post.disconnect
                result = method(actor, body.get("account_id", ""))
            elif path in ("/internal/verify", "/internal/disconnect"):
                method = self.server.app.verify if path.endswith("/verify") else self.server.app.disconnect
                result = method(actor, str(body.get("account_id") or ""))
            else:
                return self.send_json(404, {"error": "not_found"})
            self.send_json(200, result)
        except AccountsError as exc:
            self.send_json(exc.status, exc.payload())
        except (ValueError, TypeError):
            self.send_json(400, {"error": "invalid_request", "message": "请求格式不正确。"})
        except Exception:
            self.send_json(503, {"error": "service_unavailable", "message": "TT 账号服务暂不可用，请稍后重试。"})


def main():
    os.umask(0o077)
    server = ThreadingHTTPServer(("127.0.0.1", 18981), Handler)
    server.app = AccountsApp()
    server.app.manual.start_worker()
    server.serve_forever()


if __name__ == "__main__":
    main()
