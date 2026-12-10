"""Developer-platform OAuth grants and read-only creator capability queries."""
import json
import re
import secrets
import time
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import ProxyHandler, Request, build_opener

from .errors import AccountsError
from .service import NoRedirect, actor_identity


class DeveloperAPI:
    def call(self, endpoint, *, form=None, token=None):
        if endpoint not in ("oauth/token/", "oauth/revoke/", "post/publish/creator_info/query/"):
            raise ValueError("Unsupported Direct Post endpoint")
        headers = {"Accept": "application/json"}
        if form is not None:
            body = urlencode(form).encode()
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        else:
            body = b"{}"
            headers.update({"Authorization": "Bearer " + token, "Content-Type": "application/json; charset=UTF-8"})
        request = Request("https://open.tiktokapis.com/v2/" + endpoint, data=body, headers=headers)
        try:
            try:
                response = build_opener(ProxyHandler({}), NoRedirect()).open(request, timeout=18)
            except HTTPError as exc:
                response = exc
            with response:
                raw = response.read(262145)
                if len(raw) > 262144:
                    raise ValueError()
                result = json.loads(raw) if raw else {}
                status = response.getcode()
            if not isinstance(result, dict):
                raise ValueError()
        except (ValueError, OSError):
            raise AccountsError("tiktok_connection_error", "暂时无法查询 TikTok 开发者接口，请稍后重试。", 502) from None
        error = result.get("error", {})
        code = error.get("code") if isinstance(error, dict) else error
        creator_query = endpoint == "post/publish/creator_info/query/"
        if status != 200 or (code != "ok" if creator_query else code not in (None, "", "ok")):
            code = re.sub(r"[^A-Za-z0-9_]", "", str(code or status))[:64]
            detail = error if isinstance(error, dict) else result
            rid = re.sub(r"[^A-Za-z0-9_-]", "", str(detail.get("log_id") or ""))[:100]
            raise AccountsError("direct_post_api_error", "TikTok Direct Post 返回 " + code, 429 if status == 429 else 502, rid, code)
        return result.get("data") if creator_query else result


class DirectPost:
    def __init__(self, app, env):
        self.app = app
        self.api = DeveloperAPI()
        self.key = env.get("TT_DIRECT_POST_CLIENT_KEY", "").strip()
        self.secret = env.get("TT_DIRECT_POST_CLIENT_SECRET", "").strip()
        self.configured = bool(self.key and self.secret)
        with app.db() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS direct_post_grants(
                id TEXT PRIMARY KEY, client_key TEXT NOT NULL, open_id TEXT NOT NULL,
                tenant_key TEXT NOT NULL, user_id TEXT NOT NULL, token TEXT NOT NULL,
                expires REAL NOT NULL, username TEXT NOT NULL DEFAULT '', max_seconds INTEGER,
                checked REAL, last_error TEXT NOT NULL DEFAULT '', UNIQUE(client_key,open_id))""")

    def require_config(self):
        if not self.configured:
            raise AccountsError("direct_post_unconfigured", "请先配置 TikTok for Developers 应用的 Direct Post 权限和凭据。", 409)

    def authorization(self, state):
        query = urlencode({"client_key": self.key, "scope": "video.publish", "response_type": "code",
                           "redirect_uri": self.app.redirect_uri, "state": state, "disable_auto_auth": "1"})
        return {"authorization_url": "https://www.tiktok.com/v2/auth/authorize/?" + query}

    def token(self, fields):
        return self.api.call("oauth/token/", form=dict(fields, client_key=self.key, client_secret=self.secret))

    def encoded(self, grant):
        if not isinstance(grant, dict) or not all(isinstance(grant.get(k), str) and grant[k]
                   for k in ("open_id", "access_token", "refresh_token")):
            raise AccountsError("invalid_token_response", "TikTok 返回的授权信息不完整。", 502)
        if "video.publish" not in self.app.grant_scopes(grant):
            raise AccountsError("scope_missing", "请在 TikTok 授权页勾选视频发布权限。", 409)
        seconds = self.app.duration(grant, "expires_in", 0)
        if seconds <= 0:
            raise AccountsError("invalid_token_response", "TikTok 授权有效期无效。", 502)
        return self.app.cipher.encrypt(json.dumps(grant).encode()).decode(), time.time() + seconds

    def complete(self, actor, code):
        self.require_config()
        grant = self.token({"code": code, "grant_type": "authorization_code", "redirect_uri": self.app.redirect_uri})
        encrypted, expires = self.encoded(grant)
        with self.app.lock("dp-open:" + grant["open_id"]):
            with self.app.db() as db:
                old = db.execute("SELECT id FROM direct_post_grants WHERE client_key=? AND open_id=?",
                                 (self.key, grant["open_id"])).fetchone()
            aid = old["id"] if old else "dp_" + secrets.token_hex(12)
            with self.app.lock(aid), self.app.db() as db:
                db.execute("""INSERT INTO direct_post_grants(id,client_key,open_id,tenant_key,user_id,token,expires)
                    VALUES(?,?,?,?,?,?,?) ON CONFLICT(client_key,open_id) DO UPDATE SET
                    tenant_key=excluded.tenant_key,user_id=excluded.user_id,token=excluded.token,expires=excluded.expires,
                    username='',max_seconds=NULL,checked=NULL,last_error=''""",
                           (aid, self.key, grant["open_id"], *actor_identity(actor), encrypted, expires))
                self.app.event(db, aid, "direct_post_authorized", actor)
        try:
            self.verify(actor, aid)
        except AccountsError:
            return "direct_post_pending"
        return "direct_post_success"

    def list_accounts(self, actor):
        with self.app.db() as db:
            rows = db.execute("""SELECT id,username,max_seconds,checked,last_error FROM direct_post_grants
                WHERE client_key=? AND tenant_key=? AND user_id=? ORDER BY checked DESC,id""",
                              (self.key, *actor_identity(actor))).fetchall()
        return [dict(row) for row in rows]

    def get(self, actor, aid):
        self.require_config()
        with self.app.db() as db:
            row = db.execute("SELECT * FROM direct_post_grants WHERE id=? AND client_key=? AND tenant_key=? AND user_id=?",
                             (aid, self.key, *actor_identity(actor))).fetchone()
        if not row:
            raise AccountsError("account_not_found", "该 Direct Post 授权不属于当前后台用户，或已解除。", 404)
        return row

    def access_token(self, row):
        grant = json.loads(self.app.cipher.decrypt(row["token"].encode()))
        if row["expires"] <= time.time() + 120:
            grant = self.token({"grant_type": "refresh_token", "refresh_token": grant["refresh_token"]})
            encrypted, expires = self.encoded(grant)
            if grant["open_id"] != row["open_id"]:
                raise AccountsError("identity_mismatch", "TikTok 续期返回了不同的账号。", 502)
            with self.app.db() as db:
                db.execute("UPDATE direct_post_grants SET token=?,expires=? WHERE id=?", (encrypted, expires, row["id"]))
        return grant["access_token"]

    def verify(self, actor, aid):
        with self.app.lock(aid):
            row = self.get(actor, aid)
            try:
                data = self.api.call("post/publish/creator_info/query/", token=self.access_token(row))
                username = data.get("creator_username") if isinstance(data, dict) else None
                limit = data.get("max_video_post_duration_sec") if isinstance(data, dict) else None
                if not isinstance(username, str) or not username.strip() or type(limit) is not int or limit <= 0:
                    raise AccountsError("invalid_creator_info", "TikTok 未返回完整的账号名称和有效时长上限。", 502)
            except AccountsError as exc:
                with self.app.db() as db:
                    db.execute("UPDATE direct_post_grants SET last_error=?,max_seconds=NULL,checked=NULL WHERE id=?",
                               (exc.message, aid))
                raise
            checked = time.time()
            with self.app.db() as db:
                db.execute("UPDATE direct_post_grants SET username=?,max_seconds=?,checked=?,last_error='' WHERE id=?",
                           (username, limit, checked, aid))
        return {"username": username, "max_seconds": limit, "checked": checked}

    def disconnect(self, actor, aid):
        with self.app.lock(aid):
            row = self.get(actor, aid)
            self.api.call("oauth/revoke/", form={"client_key": self.key, "client_secret": self.secret,
                                                  "token": self.access_token(row)})
            with self.app.db() as db:
                db.execute("DELETE FROM direct_post_grants WHERE id=?", (aid,))
                self.app.event(db, aid, "direct_post_disconnected", actor)
        return {"disconnected": True}
