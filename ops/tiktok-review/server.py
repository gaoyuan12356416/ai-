"""Isolated TikTok review workspace. Never imports the production application."""
import base64
import hashlib
import hmac
import json
import logging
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
from urllib.request import HTTPRedirectHandler, Request, build_opener

from cryptography.fernet import Fernet

BASE = "/tiktok-review"
CALLBACK = "/tt-oauth/callback/"
SCOPES = ["user.info.basic", "video.publish"]
COOKIE = "__Host-yl_tt_review"
STATIC = Path(__file__).resolve().parent / "static"
API_ROOT = "https://business-api.tiktok.com/open_api/v1.3/"
log = logging.getLogger("tiktok-review")


class ReviewError(Exception):
    def __init__(self, code, message, status=400, request_id="", platform_code=""):
        self.code, self.message, self.status = code, message, status
        self.request_id, self.platform_code = request_id, platform_code


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def password_hash(password, salt=None):
    salt = salt or secrets.token_hex(16)
    value = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 310000)
    return salt + ":" + value.hex()


def password_matches(password, expected):
    try:
        return hmac.compare_digest(password_hash(password, expected.split(":")[0]), expected)
    except (ValueError, TypeError):
        return False


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class TikTokClient:
    """Only fixed official endpoints; no caller-selected upstream URLs."""
    def call(self, endpoint, body=None, token=None, params=None):
        allowed = {"tt_user/oauth2/token/", "tt_user/oauth2/refresh_token/",
                   "tt_user/oauth2/revoke/", "business/get/", "business/video/settings/",
                   "business/video/publish/", "business/publish/status/",
                   "business/property/add/", "business/property/verify/"}
        if endpoint not in allowed:
            raise ReviewError("endpoint_unavailable", "This API is not available in the review workspace.", 403)
        url = API_ROOT + endpoint + (("?" + urlencode(params)) if params else "")
        headers = {"Accept": "application/json", "Content-Type": "application/json"}
        if token:
            headers["Access-Token"] = token
        request = Request(url, data=json.dumps(body).encode() if body is not None else None, headers=headers)
        try:
            with build_opener(NoRedirect()).open(request, timeout=20) as response:
                data = json.loads(response.read(1024 * 1024))
        except (HTTPError, URLError, TimeoutError, ValueError, OSError):
            # Upstream errors may echo credentials; never log their raw bodies.
            raise ReviewError("tiktok_connection_error", "TikTok could not complete this request. Please try again.", 502)
        if not isinstance(data, dict) or "code" not in data:
            raise ReviewError("tiktok_connection_error", "TikTok returned an unreadable response; the outcome must be checked.", 502)
        request_id = re.sub(r"[^0-9A-Za-z_-]", "", str(data.get("request_id", "")))[:160]
        if data.get("code") != 0:
            code = re.sub(r"[^0-9A-Za-z_-]", "", str(data.get("code", "unknown")))[:32]
            raise ReviewError("tiktok_api_error", "TikTok returned error " + code + ". Contact support with the request ID.", 502, request_id, code)
        result = data.get("data") or {}
        if not isinstance(result, dict):
            raise ReviewError("tiktok_connection_error", "TikTok returned an unreadable response; the outcome must be checked.", 502)
        return {**result, "_request_id": request_id}


class ReviewApp:
    def __init__(self, env=None, client=None):
        env = os.environ if env is None else env
        self.origin = env.get("REVIEW_ORIGIN", "https://ai.yingliangads.com").rstrip("/")
        self.username = env.get("REVIEW_USERNAME", "tiktok-reviewer")
        self.password = env.get("REVIEW_PASSWORD_HASH", "")
        self.client_id = env.get("TT_REVIEW_CLIENT_ID", "")
        self.client_secret = env.get("TT_REVIEW_CLIENT_SECRET", "")
        self.auth_url = env.get("TT_REVIEW_AUTHORIZATION_URL", "")
        self.redirect_uri = env.get("TT_REVIEW_REDIRECT_URI", self.origin + CALLBACK)
        if self.redirect_uri not in (self.origin + CALLBACK, self.origin + CALLBACK.rstrip("/")):
            raise ValueError("The callback must stay on the isolated OAuth route at REVIEW_ORIGIN")
        self.invite_hash = env.get("TT_TEST_INVITE_HASH", "")
        self.invite_expires = float(env.get("TT_TEST_INVITE_EXPIRES", "0"))
        self.local = self.origin.startswith("http://127.0.0.1:")
        self.cookie_name = "yl_tt_review_local" if self.local else COOKIE
        self.root = Path(env.get("REVIEW_DATA_DIR", "/mnt/data-disk/tiktok-review/state"))
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.db_path = self.root / "review.sqlite3"
        self.cipher = Fernet(env["REVIEW_ENCRYPTION_KEY"].encode())
        self.client = client or TikTokClient()
        self.lock = threading.RLock()
        self.rate_lock = threading.Lock()
        self.attempts = {}
        if not self.password:
            raise ValueError("REVIEW_PASSWORD_HASH is required")
        if any((self.client_id, self.client_secret, self.auth_url)) and not all((self.client_id, self.client_secret, self.auth_url)):
            raise ValueError("Configure all three TT_REVIEW OAuth values together")
        if self.auth_url:
            parsed = urlsplit(self.auth_url)
            query = parse_qs(parsed.query)
            if (parsed.scheme != "https" or parsed.netloc != "www.tiktok.com" or
                    parsed.path.rstrip("/") != "/v2/auth/authorize" or parsed.fragment or
                    query.get("client_key") != [self.client_id] or
                    query.get("redirect_uri") != [self.redirect_uri]):
                raise ValueError("Use the official account holder authorization URL for this exact callback")
        with self.db() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS sessions (id TEXT PRIMARY KEY, csrf TEXT NOT NULL, expires REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS session_roles (session_id TEXT PRIMARY KEY, role TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS retained_accounts (account_id TEXT PRIMARY KEY,
                    first_authorized REAL NOT NULL, last_authorized REAL NOT NULL,
                    refresh_available INTEGER NOT NULL, refresh_expires REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS oauth_states (id TEXT PRIMARY KEY, session_id TEXT NOT NULL, mode TEXT NOT NULL, expires REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS accounts (id TEXT PRIMARY KEY, session_id TEXT NOT NULL, mode TEXT NOT NULL,
                    display_name TEXT NOT NULL, open_id TEXT NOT NULL, scopes TEXT NOT NULL, token TEXT, expires REAL, settings TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS posts (id TEXT PRIMARY KEY, session_id TEXT NOT NULL, operation_id TEXT NOT NULL,
                    fingerprint TEXT NOT NULL, account_id TEXT NOT NULL, caption TEXT NOT NULL, options TEXT NOT NULL, created REAL NOT NULL,
                    UNIQUE(session_id, operation_id));
                CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY, session_id TEXT NOT NULL, event TEXT NOT NULL, detail TEXT NOT NULL, created REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS live_posts (id TEXT PRIMARY KEY, session_id TEXT NOT NULL,
                    operation_id TEXT NOT NULL, fingerprint TEXT NOT NULL, account_key TEXT NOT NULL,
                    account_name TEXT NOT NULL, material_id TEXT NOT NULL, caption TEXT NOT NULL,
                    options TEXT NOT NULL, status TEXT NOT NULL, share_id TEXT NOT NULL DEFAULT '',
                    request_id TEXT NOT NULL DEFAULT '', platform_code TEXT NOT NULL DEFAULT '',
                    post_ids TEXT NOT NULL DEFAULT '[]', reason TEXT NOT NULL DEFAULT '',
                    created REAL NOT NULL, updated REAL NOT NULL, UNIQUE(session_id,operation_id));
            """)
            # The shared entry is now authorization-only. Preserve any grants already
            # connected through the earlier test invitation before expiring its session.
            db.execute("INSERT OR IGNORE INTO retained_accounts SELECT accounts.id,0,0,0,0 FROM accounts JOIN session_roles ON accounts.session_id=session_roles.session_id WHERE accounts.mode='live' AND session_roles.role IN ('integration_tester','account_authorizer')")
            db.execute("UPDATE session_roles SET role='account_authorizer' WHERE role='integration_tester'")
            # Interrupted requests remain ambiguous. Never automatically repeat the write.
            db.execute("UPDATE live_posts SET status='OUTCOME_UNKNOWN',reason='service_interrupted' WHERE status='SUBMITTING'")
        if os.name != "nt":
            os.chmod(self.db_path, 0o600)
        self.cleanup()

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

    def cleanup(self):
        with self.db() as db:
            db.execute("DELETE FROM accounts WHERE session_id IN (SELECT id FROM sessions WHERE expires < ?) AND id NOT IN (SELECT account_id FROM retained_accounts)", (time.time(),))
            for table in ("posts", "events", "oauth_states", "session_roles"):
                db.execute("DELETE FROM " + table + " WHERE session_id IN (SELECT id FROM sessions WHERE expires < ?)", (time.time(),))
            db.execute("DELETE FROM sessions WHERE expires < ?", (time.time(),))
            db.execute("DELETE FROM oauth_states WHERE expires < ?", (time.time(),))

    def event(self, db, sid, event, detail):
        db.execute("INSERT INTO events(session_id,event,detail,created) VALUES (?,?,?,?)", (sid, event, detail, time.time()))

    def login(self, username, password, ip):
        now = time.time()
        key = digest(ip)
        with self.rate_lock:
            self.attempts = {k: v for k, v in self.attempts.items() if v[-1] > now - 900}
            recent = [x for x in self.attempts.get(key, []) if x > now - 900]
            if len(recent) >= 10:
                raise ReviewError("login_rate_limited", "Too many failed attempts. Try again in 15 minutes.", 429)
        valid_user = hmac.compare_digest(str(username), self.username)
        valid_password = password_matches(str(password), self.password)
        if not valid_user or not valid_password:
            with self.rate_lock:
                self.attempts[key] = recent + [now]
            raise ReviewError("invalid_login", "The review username or password is incorrect.", 401)
        token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(24)
        sid = digest(token)
        self.cleanup()
        with self.db() as db:
            db.execute("INSERT INTO sessions(id,csrf,expires) VALUES (?,?,?)", (sid, csrf, now + 12 * 3600))
            self.event(db, sid, "review_login", "An isolated review session was created.")
        return token, {"authenticated": True, "csrf": csrf}

    def session(self, token):
        if not token:
            raise ReviewError("review_login_required", "Sign in with your reviewer credentials.", 401)
        with self.db() as db:
            row = db.execute("SELECT sessions.*,COALESCE(session_roles.role,'tiktok_reviewer') AS role FROM sessions LEFT JOIN session_roles ON sessions.id=session_roles.session_id WHERE id=? AND expires>?", (digest(token), time.time())).fetchone()
        if row is None:
            raise ReviewError("review_login_required", "Your review session has expired. Please sign in again.", 401)
        return dict(row)

    def account(self, sid, aid):
        with self.db() as db:
            row = db.execute("SELECT * FROM accounts WHERE id=? AND session_id=?", (aid, sid)).fetchone()
        if row is None:
            raise ReviewError("account_not_found", "This account does not belong to your review session.", 404)
        return dict(row)

    def property_info(self):
        try:
            value = json.loads((self.root / "url-property.json").read_text())
            if value.get("url") == self.origin + BASE + "/" and value.get("app_id") == self.client_id:
                return value
        except (OSError, ValueError):
            pass
        return {}

    def config(self, session=None):
        return {"oauth_ready": bool(self.auth_url), "live_publishing": bool(session and session.get("role") == "integration_tester" and self.auth_url),
                "sample_url_verified": self.property_info().get("property_status") == 1,
                "app_id": self.client_id, "test_access_expires": self.invite_expires,
                "callback": self.redirect_uri, "scopes": SCOPES,
                "status": "Official OAuth configured" if self.auth_url else "New app approval and credentials pending"}

    def snapshot(self, session):
        sid = session["id"]
        with self.db() as db:
            accounts = [dict(x) for x in db.execute("SELECT a.id,a.mode,a.display_name,a.scopes,a.settings,a.expires AS access_token_expires,r.first_authorized,r.last_authorized,r.refresh_available,r.refresh_expires FROM accounts a LEFT JOIN retained_accounts r ON a.id=r.account_id WHERE a.session_id=?", (sid,))]
            posts = [dict(x) for x in db.execute("SELECT id,account_id,caption,created,options FROM posts WHERE session_id=? ORDER BY created DESC LIMIT 50", (sid,))]
            events = [dict(x) for x in db.execute("SELECT event,detail,created FROM events WHERE session_id=? ORDER BY id DESC LIMIT 30", (sid,))]
        for a in accounts:
            a["scopes"], a["settings"] = json.loads(a["scopes"]), json.loads(a["settings"])
        for p in posts:
            p["status"] = "DEMO_PROCESSING" if time.time() - p["created"] < 2 else "DEMO_COMPLETE"
            p["mode"] = "demo"
            p["options"] = json.loads(p["options"])
        return {"accounts": accounts, "posts": posts, "events": events, "config": self.config(session), "csrf": session["csrf"],
                "role": session.get("role", "tiktok_reviewer"), "live_posts": self.live_receipts(sid) if session.get("role") == "integration_tester" else []}

    def authorize(self, sid, mode):
        if mode not in ("demo", "live"):
            raise ReviewError("invalid_mode", "Select a supported connection mode.")
        if mode == "live" and not self.auth_url:
            raise ReviewError("app_approval_pending", "The new TikTok app is awaiting approval and credentials. Use the clearly labelled demo to review the workflow.", 409)
        state = secrets.token_urlsafe(32)
        with self.db() as db:
            db.execute("INSERT INTO oauth_states VALUES (?,?,?,?)", (digest(state), sid, mode, time.time() + 600))
            self.event(db, sid, "authorization_started", "Official TikTok authorization" if mode == "live" else "Demo authorization started; no TikTok request.")
        if mode == "demo":
            return {"state": state, "mode": "demo"}
        parsed = urlsplit(self.auth_url)
        params = parse_qs(parsed.query)
        params["state"], params["disable_auto_auth"] = [state], ["1"]
        return {"url": urlunsplit((parsed.scheme, parsed.netloc, parsed.path, urlencode(params, doseq=True), "")), "mode": "live"}

    def consume_state(self, sid, state, mode):
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM oauth_states WHERE id=? AND session_id=? AND mode=? AND expires>?", (digest(state), sid, mode, time.time())).fetchone()
            if not row:
                raise ReviewError("invalid_oauth_state", "This authorization request has expired or was already used. Start a new connection.")
            db.execute("DELETE FROM oauth_states WHERE id=?", (digest(state),))

    def demo_callback(self, sid, body):
        self.consume_state(sid, str(body.get("state", "")), "demo")
        if body.get("approved") is not True:
            with self.db() as db:
                self.event(db, sid, "authorization_cancelled", "Demo permission request was declined.")
            return {"cancelled": True}
        scopes = body.get("scopes", [])
        if not isinstance(scopes, list) or not set(scopes).issubset(SCOPES) or "user.info.basic" not in scopes:
            raise ReviewError("basic_permission_required", "Basic account information is required to identify the connected account.")
        aid = "demo_" + sid[:20]
        settings = {"comment_disabled": False, "duet_disabled": False, "stitch_disabled": False, "max_video_post_duration_sec": 600}
        with self.db() as db:
            db.execute("INSERT OR REPLACE INTO accounts VALUES (?,?,?,?,?,?,?,?,?)", (aid, sid, "demo", "Yingliang Review Account", "", json.dumps(scopes), None, None, json.dumps(settings)))
            self.event(db, sid, "demo_connected", "Sample account connected with " + ", ".join(scopes) + ". No real TikTok account was accessed.")
        return {"account_id": aid, "mode": "demo"}

    def live_callback(self, sid, params):
        self.consume_state(sid, params.get("state", [""])[0], "live")
        if params.get("error"):
            return "declined"
        code = params.get("auth_code", params.get("code", [""]))[0]
        if params.get("auth_code") and params.get("code") and params["auth_code"] != params["code"]:
            raise ReviewError("invalid_auth_code", "TikTok returned conflicting authorization codes.")
        if not code or len(code) > 4096 or not self.auth_url:
            raise ReviewError("invalid_auth_code", "TikTok did not return a valid authorization code.")
        result = self.client.call("tt_user/oauth2/token/", body={"client_id": self.client_id, "client_secret": self.client_secret,
            "grant_type": "authorization_code", "auth_code": code, "redirect_uri": self.redirect_uri})
        if not result.get("open_id") or not result.get("access_token"):
            raise ReviewError("invalid_token_response", "TikTok returned an incomplete authorization response.", 502)
        # Preserve the encrypted grant before optional profile retrieval, even if that read fails.
        aid = "tt_" + secrets.token_hex(12)
        token = self.cipher.encrypt(json.dumps(result).encode()).decode()
        scopes = str(result.get("scope", "")).split(",")
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            role = db.execute("SELECT role FROM session_roles WHERE session_id=?", (sid,)).fetchone()
            retain = bool(role and role["role"] in ("account_authorizer", "integration_tester"))
            if retain:
                existing = db.execute("SELECT a.id FROM accounts a JOIN retained_accounts r ON a.id=r.account_id WHERE a.open_id=? AND a.mode='live' LIMIT 1", (result["open_id"],)).fetchone()
                if existing:
                    aid = existing["id"]
            now = time.time()
            db.execute("INSERT OR REPLACE INTO accounts VALUES (?,?,?,?,?,?,?,?,?)", (aid, sid, "live", "Connected TikTok account", result["open_id"], json.dumps(scopes), token, now + int(result.get("expires_in", 86400)), "{}"))
            if retain:
                refresh_expires = now + int(result.get("refresh_token_expires_in", 0)) if result.get("refresh_token_expires_in") else 0
                db.execute("INSERT INTO retained_accounts VALUES (?,?,?,?,?) ON CONFLICT(account_id) DO UPDATE SET last_authorized=excluded.last_authorized,refresh_available=excluded.refresh_available,refresh_expires=excluded.refresh_expires",
                           (aid, now, now, int(bool(result.get("refresh_token"))), refresh_expires))
            self.event(db, sid, "tiktok_connected", "Official TikTok authorization completed. No post has been submitted.")
            if role and role["role"] == "integration_tester":
                db.execute("UPDATE live_posts SET session_id=? WHERE account_key=?", (sid, digest(self.client_id + ":" + result["open_id"])))
        try:
            self.refresh_account(sid, aid)
        except ReviewError:
            with self.db() as db:
                self.event(db, sid, "profile_read_pending", "Authorization saved; account details can be refreshed separately.")
        return "connected"

    def refresh_account(self, sid, aid):
        with self.lock:
            account = self.account(sid, aid)
            if account["mode"] == "demo":
                return {"mode": "demo", "refreshed": True}
            grant = json.loads(self.cipher.decrypt(account["token"].encode()))
            with self.db() as db:
                db.execute("UPDATE retained_accounts SET refresh_available=? WHERE account_id=?", (int(bool(grant.get("refresh_token"))), aid))
            if account["expires"] < time.time() + 120:
                new = self.client.call("tt_user/oauth2/refresh_token/", body={"client_id": self.client_id, "client_secret": self.client_secret,
                    "grant_type": "refresh_token", "refresh_token": grant["refresh_token"]})
                if new.get("open_id") != account["open_id"] or not new.get("access_token"):
                    raise ReviewError("identity_mismatch", "TikTok returned an unexpected account identity.", 502)
                grant = {**grant, **new}
                with self.db() as db:
                    db.execute("UPDATE accounts SET token=?,expires=?,scopes=? WHERE id=? AND session_id=?", (self.cipher.encrypt(json.dumps(grant).encode()).decode(), time.time() + int(grant.get("expires_in", 86400)), json.dumps(str(grant.get("scope", "")).split(",")), aid, sid))
                    refresh_expires = time.time() + int(new.get("refresh_token_expires_in", 0)) if new.get("refresh_token_expires_in") else None
                    db.execute("UPDATE retained_accounts SET refresh_available=?,refresh_expires=COALESCE(?,refresh_expires) WHERE account_id=?", (int(bool(grant.get("refresh_token"))), refresh_expires, aid))
            fields = ["display_name"]
            if "user.info.username" in str(grant.get("scope", "")).split(","):
                fields.append("username")
            profile = self.client.call("business/get/", token=grant["access_token"], params={"business_id": account["open_id"], "fields": json.dumps(fields)})
            name = str(profile.get("display_name") or "Connected TikTok account")[:160]
            filtered = {"username": str(profile.get("username") or "")[:100], "profile_checked_at": time.time()}
            with self.db() as db:
                db.execute("UPDATE accounts SET display_name=?,settings=? WHERE id=? AND session_id=?", (name, json.dumps(filtered), aid, sid))
            if "video.publish" in str(grant.get("scope", "")).split(","):
                settings = self.client.call("business/video/settings/", token=grant["access_token"], params={"business_id": account["open_id"]})
                filtered.update({key: settings[key] for key in ("comment_disabled", "duet_disabled", "stitch_disabled", "max_video_post_duration_sec", "privacy_level_options") if key in settings})
                filtered["settings_checked_at"] = time.time()
                with self.db() as db:
                    db.execute("UPDATE accounts SET settings=? WHERE id=? AND session_id=?", (json.dumps(filtered), aid, sid))
            return {"mode": "live", "refreshed": True}

    def verify_account(self, sid, aid):
        try:
            return self.refresh_account(sid, aid)
        except ReviewError as exc:
            with self.db() as db:
                row = db.execute("SELECT settings FROM accounts WHERE id=? AND session_id=?", (aid, sid)).fetchone()
                if row:
                    settings = json.loads(row["settings"])
                    settings.update(last_check_error=exc.code, last_check_at=time.time())
                    db.execute("UPDATE accounts SET settings=? WHERE id=? AND session_id=?", (json.dumps(settings), aid, sid))
            raise

    def disconnect(self, sid, aid):
        with self.lock:
            account = self.account(sid, aid)
            if account["mode"] == "live":
                grant = json.loads(self.cipher.decrypt(account["token"].encode()))
                self.client.call("tt_user/oauth2/revoke/", body={"client_id": self.client_id, "client_secret": self.client_secret, "access_token": grant["access_token"]})
            with self.db() as db:
                db.execute("DELETE FROM accounts WHERE id=? AND session_id=?", (aid, sid))
                db.execute("DELETE FROM retained_accounts WHERE account_id=?", (aid,))
                self.event(db, sid, "account_disconnected", "Demo connection removed." if account["mode"] == "demo" else "TikTok confirmed revocation; the stored grant was removed.")
        return {"disconnected": True}

    def test_login(self, invite):
        if (not self.invite_hash or len(str(invite)) > 256 or time.time() >= self.invite_expires or
                not hmac.compare_digest(digest(str(invite)), self.invite_hash)):
            raise ReviewError("invalid_test_invitation", "测试链接无效或已到期，请联系盈量获取新的测试入口。", 401)
        return self.authorization_session()

    def authorization_session(self):
        token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(24)
        with self.db() as db:
            db.execute("INSERT INTO sessions(id,csrf,expires) VALUES (?,?,?)",
                       (digest(token), csrf, time.time() + 12 * 3600))
            db.execute("INSERT INTO session_roles(session_id,role) VALUES (?,?)", (digest(token), "account_authorizer"))
            self.event(db, digest(token), "authorization_session", "An isolated authorization-only session was created.")
        return token, {"authenticated": True, "csrf": csrf, "role": "account_authorizer"}

    def logout(self, sid):
        with self.db() as db:
            db.execute("DELETE FROM accounts WHERE session_id=? AND id NOT IN (SELECT account_id FROM retained_accounts)", (sid,))
            for table in ("posts", "events", "oauth_states", "session_roles"):
                db.execute("DELETE FROM " + table + " WHERE session_id=?", (sid,))
            db.execute("DELETE FROM sessions WHERE id=?", (sid,))

    def require_tester(self, sid, publishing=False):
        with self.db() as db:
            session = db.execute("SELECT role FROM sessions JOIN session_roles ON sessions.id=session_roles.session_id WHERE id=? AND expires>?", (sid, time.time())).fetchone()
        if not session or session["role"] != "integration_tester":
            raise ReviewError("test_access_required", "真实发布仅在独立联调入口开放，普通审核账号只能运行演示。", 403)
        if publishing and time.time() >= self.invite_expires:
            raise ReviewError("test_phase_expired", "本轮测试入口已到期，历史回执仍可查看。请联系盈量续期开启新的测试。", 403)

    def live_receipts(self, sid):
        with self.db() as db:
            rows = [dict(x) for x in db.execute("SELECT id,account_name,material_id,caption,options,status,share_id,request_id,platform_code,post_ids,reason,created,updated FROM live_posts WHERE session_id=? ORDER BY created DESC LIMIT 50", (sid,))]
        for row in rows:
            row["options"] = json.loads(row["options"])
            row["post_ids"] = json.loads(row["post_ids"])
            row["mode"] = "live"
        return rows

    def publish_live(self, sid, body):
        self.require_tester(sid, publishing=True)
        account = self.account(sid, str(body.get("account_id", "")))
        if account["mode"] != "live":
            raise ReviewError("real_account_required", "请先完成真实 TikTok 授权，再选择授权后的测试账号。")
        if any(body.get(key) is not True for key in ("consent", "rights_confirmed", "test_account_confirmed")):
            raise ReviewError("consent_required", "请确认样片权利、测试账号及公开发布操作。")
        if body.get("material_id") != "review-sample-v1":
            raise ReviewError("invalid_material", "联调仅使用指定的 8 秒原创审核样片。")
        caption = str(body.get("caption", "")).strip()
        if not caption.startswith("[TEST]") or len(caption.encode("utf-16-le")) // 2 > 2200:
            raise ReviewError("invalid_caption", "文案必须以 [TEST] 开头，且不超过 2,200 个 UTF-16 字符。")
        operation = str(body.get("operation_id", ""))
        if not re.fullmatch(r"[a-zA-Z0-9_-]{16,80}", operation):
            raise ReviewError("invalid_operation_id", "请刷新测试页面后重试。")
        options = {k: body.get(k) is True for k in ("disable_comment", "disable_duet", "disable_stitch", "is_brand_organic", "is_branded_content", "is_ai_generated")}
        key = digest(self.client_id + ":" + account["open_id"])
        fingerprint = digest(json.dumps([key, caption, options], sort_keys=True))
        with self.db() as db:
            existing = db.execute("SELECT id,fingerprint FROM live_posts WHERE session_id=? AND operation_id=?", (sid, operation)).fetchone()
        if existing:
            if existing["fingerprint"] != fingerprint:
                raise ReviewError("operation_conflict", "这次提交编号已经用于其他内容，请查看原回执。", 409)
            return {"id": existing["id"], "reused": True}
        if self.property_info().get("property_status") != 1:
            raise ReviewError("sample_url_unverified", "样片网址的 TikTok 所有权验证尚未完成，暂不能发送发布请求。", 409)
        # Refresh settings immediately before submission; failed reads cannot silently enable interactions.
        self.refresh_account(sid, account["id"])
        account = self.account(sid, account["id"])
        if "video.publish" not in json.loads(account["scopes"]):
            raise ReviewError("permission_not_granted", "未授权 video.publish，请重新连接并同意视频发布权限。", 403)
        settings = json.loads(account["settings"])
        if not settings.get("settings_checked_at") or int(settings.get("max_video_post_duration_sec", 0)) < 8:
            raise ReviewError("account_settings_unavailable", "未能确认此账号支持发布 8 秒视频，请刷新账号后检查。", 409)
        for suffix in ("comment", "duet", "stitch"):
            if settings.get(suffix + "_disabled") is True and not options["disable_" + suffix]:
                raise ReviewError("interaction_not_allowed", "TikTok 账号设置不允许开启 " + suffix + "，请关闭该互动选项。", 409)
        name = "@" + settings["username"] if settings.get("username") else account["display_name"]
        if body.get("confirmed_account") != name:
            raise ReviewError("account_confirmation_changed", "目标账号资料发生变化，请刷新并重新核对后再发布。", 409)
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute("SELECT id,fingerprint FROM live_posts WHERE session_id=? AND operation_id=?", (sid, operation)).fetchone()
            if existing:
                if existing["fingerprint"] != fingerprint:
                    raise ReviewError("operation_conflict", "这次提交编号已经用于其他内容，请查看原回执。", 409)
                return {"id": existing["id"], "reused": True}
            # Covers double clicks, new operation IDs, reconnects and uncertain network outcomes.
            previous = db.execute("SELECT id,status FROM live_posts WHERE account_key=? AND material_id='review-sample-v1' AND status NOT IN ('FAILED','REJECTED') ORDER BY created DESC LIMIT 1", (key,)).fetchone()
            if previous:
                db.execute("UPDATE live_posts SET session_id=? WHERE id=?", (sid, previous["id"]))
                return {"id": previous["id"], "reused": True}
            pid, now = "tt_test_" + secrets.token_hex(12), time.time()
            db.execute("INSERT INTO live_posts(id,session_id,operation_id,fingerprint,account_key,account_name,material_id,caption,options,status,created,updated) VALUES (?,?,?,?,?,?,?,?,?,'SUBMITTING',?,?)",
                       (pid, sid, operation, fingerprint, key, name, "review-sample-v1", caption, json.dumps(options), now, now))
            self.event(db, sid, "live_publish_requested", "The tester explicitly confirmed one public review sample post. Receipt: " + pid)
        grant = json.loads(self.cipher.decrypt(account["token"].encode()))
        try:
            result = self.client.call("business/video/publish/", token=grant["access_token"], body={
                "business_id": account["open_id"], "video_url": self.origin + BASE + "/sample.mp4",
                "post_info": {"caption": caption, **options}})
            share_id = str(result.get("share_id") or "")[:250]
            status = "PROCESSING" if share_id else "OUTCOME_UNKNOWN"
            with self.db() as db:
                db.execute("UPDATE live_posts SET status=?,share_id=?,request_id=?,reason=?,updated=? WHERE id=?",
                           (status, share_id, result.get("_request_id", ""), "" if share_id else "missing_share_id", time.time(), pid))
        except Exception as exc:
            # A nonzero structured platform response is a rejection; transport/crash outcomes are unknown.
            rejected = isinstance(exc, ReviewError) and exc.code == "tiktok_api_error"
            with self.db() as db:
                db.execute("UPDATE live_posts SET status=?,reason=?,request_id=?,platform_code=?,updated=? WHERE id=?",
                           ("REJECTED" if rejected else "OUTCOME_UNKNOWN", "platform_rejected" if rejected else "submission_outcome_unknown",
                            getattr(exc, "request_id", ""), getattr(exc, "platform_code", ""), time.time(), pid))
        return {"id": pid, "reused": False}

    def refresh_live_post(self, sid, pid):
        self.require_tester(sid)
        with self.db() as db:
            row = db.execute("SELECT * FROM live_posts WHERE id=? AND session_id=?", (pid, sid)).fetchone()
            accounts = [dict(x) for x in db.execute("SELECT * FROM accounts WHERE session_id=? AND mode='live'", (sid,))]
        if not row:
            raise ReviewError("post_not_found", "该回执不属于当前已授权账号。", 404)
        if not row["share_id"] or row["status"] in ("FAILED", "REJECTED") or (row["status"] == "PUBLISH_COMPLETE" and json.loads(row["post_ids"])):
            return {"id": pid, "status": row["status"]}
        account = next((a for a in accounts if digest(self.client_id + ":" + a["open_id"]) == row["account_key"]), None)
        if not account:
            raise ReviewError("reconnect_required", "请重新授权原测试账号以查询 TikTok 回执。", 409)
        if account["expires"] < time.time() + 120:
            self.refresh_account(sid, account["id"])
            account = self.account(sid, account["id"])
        grant = json.loads(self.cipher.decrypt(account["token"].encode()))
        result = self.client.call("business/publish/status/", token=grant["access_token"], params={"business_id": account["open_id"], "publish_id": row["share_id"]})
        status = str(result.get("status", ""))
        if status not in ("PROCESSING_DOWNLOAD", "PUBLISH_COMPLETE", "FAILED", "SEND_TO_USER_INBOX"):
            raise ReviewError("unrecognized_publish_status", "TikTok 返回了暂未识别的状态，保留原回执，可稍后继续查询。", 502)
        ids = [str(x) for x in result.get("post_ids", []) if re.fullmatch(r"\d{1,30}", str(x))] if status == "PUBLISH_COMPLETE" else []
        reason = re.sub(r"[^a-zA-Z0-9 _.-]", "", str(result.get("reason", "")))[:200]
        with self.db() as db:
            db.execute("UPDATE live_posts SET status=?,post_ids=?,reason=?,updated=? WHERE id=?", (status, json.dumps(ids), reason, time.time(), pid))
        return {"id": pid, "status": status}

    def publish_demo(self, sid, body):
        account = self.account(sid, str(body.get("account_id", "")))
        if account["mode"] != "demo":
            raise ReviewError("live_publishing_disabled", "Review accounts cannot publish real TikTok posts. Select the sample account for the demo.", 403)
        if "video.publish" not in json.loads(account["scopes"]):
            raise ReviewError("permission_not_granted", "The demo video publishing permission was not granted. Reconnect and review permissions.", 403)
        if body.get("consent") is not True or body.get("rights_confirmed") is not True:
            raise ReviewError("consent_required", "Confirm the content rights and the demo publication before continuing.")
        if body.get("material_id") != "review-sample-v1":
            raise ReviewError("invalid_material", "Select the review sample video. Production materials are unavailable.")
        caption = str(body.get("caption", "")).strip()
        if not caption or len(caption.encode("utf-16-le")) // 2 > 2200:
            raise ReviewError("invalid_caption", "Enter a caption of up to 2,200 UTF-16 characters.")
        operation = str(body.get("operation_id", ""))
        if not re.fullmatch(r"[a-zA-Z0-9_-]{16,80}", operation):
            raise ReviewError("invalid_operation_id", "Refresh the page and try again.")
        options = {k: body.get(k) is True for k in ("disable_comment", "disable_duet", "disable_stitch", "is_brand_organic", "is_branded_content", "is_ai_generated")}
        fingerprint = digest(json.dumps([account["id"], caption, options], sort_keys=True))
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute("SELECT id,fingerprint FROM posts WHERE session_id=? AND operation_id=?", (sid, operation)).fetchone()
            if existing:
                if existing["fingerprint"] != fingerprint:
                    raise ReviewError("operation_conflict", "This submission was already used for different content.", 409)
                return {"id": existing["id"], "mode": "demo", "reused": True}
            pid = "demo_post_" + secrets.token_hex(8)
            db.execute("INSERT INTO posts VALUES (?,?,?,?,?,?,?,?)", (pid, sid, operation, fingerprint, account["id"], caption, json.dumps(options), time.time()))
            self.event(db, sid, "demo_post_created", "A local demo receipt was created. No request was sent to TikTok.")
        return {"id": pid, "mode": "demo", "reused": False}


class Handler(BaseHTTPRequestHandler):
    server_version = "YingliangReview"

    def log_message(self, fmt, *args):
        # Paths and query strings may carry OAuth codes. Log only the response status.
        pass

    def send(self, status, data, mime="application/json; charset=utf-8", headers=None):
        raw = json.dumps(data, ensure_ascii=False).encode() if isinstance(data, (dict, list)) else data
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; media-src 'self'; connect-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'")
        self.send_header("X-Frame-Options", "DENY")
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(raw)

    def cookie(self, token, expire=False):
        parts = [self.server.app.cookie_name + "=" + token, "Path=/", "HttpOnly", "SameSite=Lax", "Max-Age=" + ("0" if expire else "43200")]
        if not self.server.app.local:
            parts.append("Secure")
        return "; ".join(parts)

    def get_session(self):
        cookie = SimpleCookie()
        try:
            cookie.load(self.headers.get("Cookie", ""))
        except Exception:
            raise ReviewError("invalid_cookie", "Please sign in again.", 401)
        item = cookie.get(self.server.app.cookie_name)
        return self.server.app.session(item.value if item else "")

    def body(self):
        if self.headers.get("Origin") != self.server.app.origin:
            raise ReviewError("origin_rejected", "This request must originate from the review workspace.", 403)
        if self.headers.get("Content-Type", "").split(";")[0] != "application/json":
            raise ReviewError("json_required", "Send a JSON request.", 415)
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length < 2 or length > 32768:
                raise ValueError()
            value = json.loads(self.rfile.read(length))
            if not isinstance(value, dict):
                raise ValueError()
            return value
        except (ValueError, UnicodeError):
            raise ReviewError("invalid_json", "The request body is invalid or too large.")

    def handle_request(self):
        app = self.server.app
        path = urlsplit(self.path).path
        if self.command == "POST":
            body = self.body()
            if path == BASE + "/api/login":
                token, result = app.login(body.get("username", ""), body.get("password", ""), self.headers.get("X-Real-IP", self.client_address[0]))
                self.send(200, result, headers={"Set-Cookie": self.cookie(token)})
                return
            if path == BASE + "/api/test/login":
                token, result = app.test_login(body.get("invite", ""))
                self.send(200, result, headers={"Set-Cookie": self.cookie(token)})
                return
            if path == BASE + "/api/accounts/session":
                try:
                    session = self.get_session()
                    if session.get("role") == "account_authorizer":
                        self.send(200, {"authenticated": True, "csrf": session["csrf"], "role": session["role"]})
                        return
                except ReviewError as exc:
                    if exc.status != 401:
                        raise
                token, result = app.authorization_session()
                self.send(200, result, headers={"Set-Cookie": self.cookie(token)})
                return
            session = self.get_session()
            if not hmac.compare_digest(self.headers.get("X-Review-CSRF", ""), session["csrf"]):
                raise ReviewError("csrf_rejected", "Refresh the page before continuing.", 403)
            sid = session["id"]
            if path == BASE + "/api/logout":
                app.logout(sid)
                self.send(200, {"signed_out": True}, headers={"Set-Cookie": self.cookie("", True)})
                return
            actions = {
                BASE + "/api/authorize": lambda: app.authorize(sid, body.get("mode")),
                BASE + "/api/demo/callback": lambda: app.demo_callback(sid, body),
                BASE + "/api/accounts/refresh": lambda: app.verify_account(sid, str(body.get("account_id", ""))),
                BASE + "/api/accounts/disconnect": lambda: app.disconnect(sid, str(body.get("account_id", ""))),
                BASE + "/api/posts": lambda: app.publish_demo(sid, body),
                BASE + "/api/test/posts": lambda: app.publish_live(sid, body),
                BASE + "/api/test/posts/status": lambda: app.refresh_live_post(sid, str(body.get("post_id", ""))),
            }
            if path not in actions:
                raise ReviewError("route_not_found", "This function is not available in the review workspace.", 404)
            self.send(200, actions[path]())
            return
        if self.command not in ("GET", "HEAD"):
            raise ReviewError("method_not_allowed", "Unsupported method.", 405)
        if path in (CALLBACK, CALLBACK.rstrip("/")):
            if self.command != "GET":
                raise ReviewError("method_not_allowed", "The OAuth callback requires GET.", 405)
            destination = BASE + "/workspace"
            try:
                session = self.get_session()
                if session.get("role") in ("integration_tester", "account_authorizer"):
                    destination = BASE + "/accounts"
                status = app.live_callback(session["id"], parse_qs(urlsplit(self.path).query))
            except ReviewError as exc:
                status = exc.code
            self.send(303, b"", headers={"Location": destination + "?oauth=" + status})
        elif path == BASE + "/api/config":
            self.send(200, app.config())
        elif path == BASE + "/api/session":
            session = self.get_session()
            self.send(200, {"authenticated": True, "csrf": session["csrf"], "role": session["role"]})
        elif path == BASE + "/api/workspace":
            self.send(200, app.snapshot(self.get_session()))
        elif path == BASE + "/health":
            self.send(200, {"ok": True, "service": "tiktok-review", "version": os.environ.get("REVIEW_VERSION", "development")})
        elif path in (BASE + "/test", BASE + "/accounts"):
            self.send(200, (STATIC / "integration.html").read_bytes(), "text/html; charset=utf-8")
        elif path in (BASE, BASE + "/", BASE + "/login", BASE + "/workspace", BASE + "/privacy", BASE + "/terms", BASE + "/guide"):
            self.send(200, (STATIC / "index.html").read_bytes(), "text/html; charset=utf-8")
        else:
            files = {BASE + "/app.js": ("app.js", "application/javascript"), BASE + "/style.css": ("style.css", "text/css"),
                     BASE + "/integration.js": ("integration.js", "application/javascript"), BASE + "/integration.css": ("integration.css", "text/css"),
                     BASE + "/logo.jpg": ("logo.jpg", "image/jpeg"), BASE + "/sample.mp4": ("sample.mp4", "video/mp4"),
                     BASE + "/demo.mp4": ("demo.mp4", "video/mp4")}
            if path not in files:
                info = app.property_info()
                name = str(info.get("file_name", ""))
                if re.fullmatch(r"[A-Za-z0-9_-]+\.txt", name) and path == BASE + "/" + name:
                    self.send(200, str(info.get("signature", "")).encode(), "text/plain; charset=utf-8")
                    return
                raise ReviewError("route_not_found", "This function is not available in the review workspace.", 404)
            name, mime = files[path]
            raw = (STATIC / name).read_bytes()
            if name == "sample.mp4" and self.headers.get("Range"):
                match = re.fullmatch(r"bytes=(\d+)-(\d*)", self.headers["Range"])
                if not match or int(match[1]) >= len(raw):
                    self.send(416, b"", mime, {"Content-Range": "bytes */" + str(len(raw))})
                    return
                start, end = int(match[1]), min(int(match[2]) if match[2] else len(raw) - 1, len(raw) - 1)
                if end < start:
                    self.send(416, b"", mime, {"Content-Range": "bytes */" + str(len(raw))})
                    return
                self.send(206, raw[start:end + 1], mime, {"Accept-Ranges": "bytes", "Content-Range": "bytes %d-%d/%d" % (start, end, len(raw))})
            else:
                self.send(200, raw, mime, {"Accept-Ranges": "bytes"} if name == "sample.mp4" else None)

    def dispatch(self):
        try:
            self.handle_request()
        except ReviewError as exc:
            self.send(exc.status, {"error": exc.code, "message": exc.message, "request_id": exc.request_id, "platform_code": exc.platform_code})
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception:
            log.error("review_request_failed")
            self.send(500, {"error": "internal_error", "message": "The review service could not complete this request. Contact gaoyuan@yingliangads.com."})

    do_GET = do_POST = do_HEAD = do_PUT = do_DELETE = dispatch


def make_server(app, port=8897):
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.app = app
    return server


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    app = ReviewApp()
    def purge_expired():
        while True:
            time.sleep(300)
            app.cleanup()
    threading.Thread(target=purge_expired, daemon=True).start()
    make_server(app, int(os.environ.get("REVIEW_PORT", "8897"))).serve_forever()
