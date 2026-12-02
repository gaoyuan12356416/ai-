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
    def __init__(self, code, message, status=400):
        self.code, self.message, self.status = code, message, status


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
                   "tt_user/oauth2/revoke/", "business/get/", "business/video/settings/"}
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
        if data.get("code") != 0:
            code = re.sub(r"[^0-9A-Za-z_-]", "", str(data.get("code", "unknown")))[:32]
            raise ReviewError("tiktok_api_error", "TikTok returned error " + code + ". Reconnect the account or contact support.", 502)
        return data.get("data") or {}


class ReviewApp:
    def __init__(self, env=None, client=None):
        env = os.environ if env is None else env
        self.origin = env.get("REVIEW_ORIGIN", "https://ai.yingliangads.com").rstrip("/")
        self.username = env.get("REVIEW_USERNAME", "tiktok-reviewer")
        self.password = env.get("REVIEW_PASSWORD_HASH", "")
        self.client_id = env.get("TT_REVIEW_CLIENT_ID", "")
        self.client_secret = env.get("TT_REVIEW_CLIENT_SECRET", "")
        self.auth_url = env.get("TT_REVIEW_AUTHORIZATION_URL", "")
        self.redirect_uri = self.origin + CALLBACK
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
                    query.get("redirect_uri") != [self.redirect_uri]):
                raise ValueError("Use the official account holder authorization URL for this exact callback")
        with self.db() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS sessions (id TEXT PRIMARY KEY, csrf TEXT NOT NULL, expires REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS oauth_states (id TEXT PRIMARY KEY, session_id TEXT NOT NULL, mode TEXT NOT NULL, expires REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS accounts (id TEXT PRIMARY KEY, session_id TEXT NOT NULL, mode TEXT NOT NULL,
                    display_name TEXT NOT NULL, open_id TEXT NOT NULL, scopes TEXT NOT NULL, token TEXT, expires REAL, settings TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS posts (id TEXT PRIMARY KEY, session_id TEXT NOT NULL, operation_id TEXT NOT NULL,
                    fingerprint TEXT NOT NULL, account_id TEXT NOT NULL, caption TEXT NOT NULL, options TEXT NOT NULL, created REAL NOT NULL,
                    UNIQUE(session_id, operation_id));
                CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY, session_id TEXT NOT NULL, event TEXT NOT NULL, detail TEXT NOT NULL, created REAL NOT NULL);
            """)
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
            for table in ("accounts", "posts", "events", "oauth_states"):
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
            db.execute("INSERT INTO sessions VALUES (?,?,?)", (sid, csrf, now + 12 * 3600))
            self.event(db, sid, "review_login", "An isolated review session was created.")
        return token, {"authenticated": True, "csrf": csrf}

    def session(self, token):
        if not token:
            raise ReviewError("review_login_required", "Sign in with your reviewer credentials.", 401)
        with self.db() as db:
            row = db.execute("SELECT * FROM sessions WHERE id=? AND expires>?", (digest(token), time.time())).fetchone()
        if row is None:
            raise ReviewError("review_login_required", "Your review session has expired. Please sign in again.", 401)
        return dict(row)

    def account(self, sid, aid):
        with self.db() as db:
            row = db.execute("SELECT * FROM accounts WHERE id=? AND session_id=?", (aid, sid)).fetchone()
        if row is None:
            raise ReviewError("account_not_found", "This account does not belong to your review session.", 404)
        return dict(row)

    def config(self):
        return {"oauth_ready": bool(self.auth_url), "live_publishing": False,
                "callback": self.redirect_uri, "scopes": SCOPES,
                "status": "Official OAuth configured" if self.auth_url else "New app approval and credentials pending"}

    def snapshot(self, session):
        sid = session["id"]
        with self.db() as db:
            accounts = [dict(x) for x in db.execute("SELECT id,mode,display_name,scopes,settings FROM accounts WHERE session_id=?", (sid,))]
            posts = [dict(x) for x in db.execute("SELECT id,account_id,caption,created,options FROM posts WHERE session_id=? ORDER BY created DESC LIMIT 50", (sid,))]
            events = [dict(x) for x in db.execute("SELECT event,detail,created FROM events WHERE session_id=? ORDER BY id DESC LIMIT 30", (sid,))]
        for a in accounts:
            a["scopes"], a["settings"] = json.loads(a["scopes"]), json.loads(a["settings"])
        for p in posts:
            p["status"] = "DEMO_PROCESSING" if time.time() - p["created"] < 2 else "DEMO_COMPLETE"
            p["mode"] = "demo"
            p["options"] = json.loads(p["options"])
        return {"accounts": accounts, "posts": posts, "events": events, "config": self.config(), "csrf": session["csrf"]}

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
        code = params.get("auth_code", [""])[0]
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
            db.execute("INSERT INTO accounts VALUES (?,?,?,?,?,?,?,?,?)", (aid, sid, "live", "Connected TikTok account", result["open_id"], json.dumps(scopes), token, time.time() + int(result.get("expires_in", 86400)), "{}"))
            self.event(db, sid, "tiktok_connected", "Official TikTok authorization completed. Publishing remains unavailable in the review workspace.")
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
            if account["expires"] < time.time() + 120:
                new = self.client.call("tt_user/oauth2/refresh_token/", body={"client_id": self.client_id, "client_secret": self.client_secret,
                    "grant_type": "refresh_token", "refresh_token": grant["refresh_token"]})
                if new.get("open_id") != account["open_id"] or not new.get("access_token"):
                    raise ReviewError("identity_mismatch", "TikTok returned an unexpected account identity.", 502)
                grant = {**grant, **new}
                with self.db() as db:
                    db.execute("UPDATE accounts SET token=?,expires=?,scopes=? WHERE id=? AND session_id=?", (self.cipher.encrypt(json.dumps(grant).encode()).decode(), time.time() + int(grant.get("expires_in", 86400)), json.dumps(str(grant.get("scope", "")).split(",")), aid, sid))
            profile = self.client.call("business/get/", token=grant["access_token"], params={"business_id": account["open_id"], "fields": json.dumps(["display_name", "profile_image"])})
            name = str(profile.get("display_name") or "Connected TikTok account")[:160]
            with self.db() as db:
                db.execute("UPDATE accounts SET display_name=? WHERE id=? AND session_id=?", (name, aid, sid))
            if "video.publish" in str(grant.get("scope", "")).split(","):
                settings = self.client.call("business/video/settings/", token=grant["access_token"], params={"business_id": account["open_id"]})
                filtered = {key: settings[key] for key in ("comment_disabled", "duet_disabled", "stitch_disabled", "max_video_post_duration_sec", "privacy_level_options") if key in settings}
                with self.db() as db:
                    db.execute("UPDATE accounts SET settings=? WHERE id=? AND session_id=?", (json.dumps(filtered), aid, sid))
            return {"mode": "live", "refreshed": True}

    def disconnect(self, sid, aid):
        with self.lock:
            account = self.account(sid, aid)
            if account["mode"] == "live":
                grant = json.loads(self.cipher.decrypt(account["token"].encode()))
                self.client.call("tt_user/oauth2/revoke/", body={"client_id": self.client_id, "client_secret": self.client_secret, "access_token": grant["access_token"]})
            with self.db() as db:
                db.execute("DELETE FROM accounts WHERE id=? AND session_id=?", (aid, sid))
                self.event(db, sid, "account_disconnected", "Demo connection removed." if account["mode"] == "demo" else "TikTok confirmed revocation; the stored grant was removed.")
        return {"disconnected": True}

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
            session = self.get_session()
            if not hmac.compare_digest(self.headers.get("X-Review-CSRF", ""), session["csrf"]):
                raise ReviewError("csrf_rejected", "Refresh the page before continuing.", 403)
            sid = session["id"]
            if path == BASE + "/api/logout":
                with app.db() as db:
                    for table in ("accounts", "posts", "events", "oauth_states"):
                        db.execute("DELETE FROM " + table + " WHERE session_id=?", (sid,))
                    db.execute("DELETE FROM sessions WHERE id=?", (sid,))
                self.send(200, {"signed_out": True}, headers={"Set-Cookie": self.cookie("", True)})
                return
            actions = {
                BASE + "/api/authorize": lambda: app.authorize(sid, body.get("mode")),
                BASE + "/api/demo/callback": lambda: app.demo_callback(sid, body),
                BASE + "/api/accounts/refresh": lambda: app.refresh_account(sid, str(body.get("account_id", ""))),
                BASE + "/api/accounts/disconnect": lambda: app.disconnect(sid, str(body.get("account_id", ""))),
                BASE + "/api/posts": lambda: app.publish_demo(sid, body),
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
            try:
                session = self.get_session()
                status = app.live_callback(session["id"], parse_qs(urlsplit(self.path).query))
            except ReviewError as exc:
                status = exc.code
            self.send(303, b"", headers={"Location": BASE + "/workspace?oauth=" + status})
        elif path == BASE + "/api/config":
            self.send(200, app.config())
        elif path == BASE + "/api/session":
            session = self.get_session()
            self.send(200, {"authenticated": True, "csrf": session["csrf"], "role": "tiktok_reviewer"})
        elif path == BASE + "/api/workspace":
            self.send(200, app.snapshot(self.get_session()))
        elif path == BASE + "/health":
            self.send(200, {"ok": True, "service": "tiktok-review", "version": os.environ.get("REVIEW_VERSION", "development")})
        elif path in (BASE, BASE + "/", BASE + "/login", BASE + "/workspace", BASE + "/privacy", BASE + "/terms", BASE + "/guide"):
            self.send(200, (STATIC / "index.html").read_bytes(), "text/html; charset=utf-8")
        else:
            files = {BASE + "/app.js": ("app.js", "application/javascript"), BASE + "/style.css": ("style.css", "text/css"),
                     BASE + "/logo.jpg": ("logo.jpg", "image/jpeg"), BASE + "/sample.mp4": ("sample.mp4", "video/mp4"),
                     BASE + "/demo.mp4": ("demo.mp4", "video/mp4")}
            if path not in files:
                raise ReviewError("route_not_found", "This function is not available in the review workspace.", 404)
            name, mime = files[path]
            self.send(200, (STATIC / name).read_bytes(), mime)

    def dispatch(self):
        try:
            self.handle_request()
        except ReviewError as exc:
            self.send(exc.status, {"error": exc.code, "message": exc.message})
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
