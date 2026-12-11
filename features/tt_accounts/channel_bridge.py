"""Canonical channel bindings and receipt-safe Business Accounts publishing.

Only the trusted promotion service can use this bridge. Tokens stay in AccountsApp.
Existing SocialKit credentials and receipts are never updated here.
"""
import hashlib
import json
import re
import time

from .errors import AccountsError


def handle(value):
    value = str(value or "").lstrip("@").lower()
    return value if re.fullmatch(r"[a-z0-9._]{1,50}", value) else ""


class ChannelBridge:
    def __init__(self, app):
        self.app = app
        with app.db() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS channel_bindings(
                    tenant TEXT NOT NULL, channel_id TEXT NOT NULL, account_id TEXT NOT NULL,
                    legacy_identity TEXT NOT NULL, username TEXT NOT NULL, verified REAL NOT NULL,
                    PRIMARY KEY(tenant,channel_id), UNIQUE(tenant,account_id));
                CREATE TABLE IF NOT EXISTS channel_publish_receipts(
                    tenant TEXT NOT NULL, job_id TEXT NOT NULL, channel_id TEXT NOT NULL,
                    account_id TEXT NOT NULL, fingerprint TEXT NOT NULL, state TEXT NOT NULL,
                    publish_id TEXT NOT NULL DEFAULT '', result TEXT NOT NULL DEFAULT '{}',
                    error TEXT NOT NULL DEFAULT '', created REAL NOT NULL, updated REAL NOT NULL,
                    PRIMARY KEY(tenant,job_id));
            """)

    def status(self, tenant):
        with self.app.db() as db:
            rows = db.execute("SELECT * FROM accounts WHERE tenant_key=? AND client_id=?",
                              (tenant, self.app.client_id)).fetchall()
            bindings = db.execute("SELECT * FROM channel_bindings WHERE tenant=?", (tenant,)).fetchall()
        accounts = {r["id"]: dict(r) for r in rows}
        items = []
        for binding in bindings:
            row = accounts.get(binding["account_id"])
            renewable = bool(row and row["refresh_available"] and
                             (not row["refresh_expires"] or row["refresh_expires"] > time.time()))
            connected = bool(row and row["token"] and not row["disconnected"] and row["verified"]
                             and "video.publish" in json.loads(row["scopes"])
                             and (row["access_expires"] > time.time() or renewable))
            items.append(dict(channel_id=binding["channel_id"], account_id=binding["account_id"],
                              username=row["username"] if row else binding["username"],
                              display_name=row["display_name"] if row else binding["username"],
                              native_channel=not binding["legacy_identity"],
                              directory_authorized=bool(row and row["token"] and not row["disconnected"]
                                                        and row["verified"] and not row["last_error"]),
                              backend_authorized=connected, authorization_source="backend",
                              authorization_status="authorized" if connected else "reauth_required",
                              last_authorized_at=row["last_authorized"] if row else 0))
        bound = {r["account_id"] for r in bindings}
        candidates = [dict(id=r["id"], username=r["username"], display_name=r["display_name"])
                      for r in rows if r["id"] not in bound and r["verified"] and not r["last_error"]
                      and r["token"] and not r["disconnected"]]
        return {"items": items, "unbound": candidates, "app_name": "盈量ai后台"}

    def bind(self, tenant, body):
        # This evidence is obtained by the promotion service from the legacy
        # credential-bound creator-info endpoint, never from a browser field.
        channel = str(body.get("channel_id") or "")
        aid = str(body.get("account_id") or "")
        username = handle(body.get("verified_username"))
        legacy = str(body.get("legacy_identity") or "")
        if not re.fullmatch(r"[1-9][0-9]{0,19}", channel) or not username or not legacy:
            raise AccountsError("identity_evidence_required", "频道身份尚未完成核验。", 409)
        with self.app.lock(aid), self.app.db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM accounts WHERE id=? AND tenant_key=? AND client_id=?",
                             (aid, tenant, self.app.client_id)).fetchone()
            if not row or not row["verified"] or row["disconnected"] or handle(row["username"]) != username:
                raise AccountsError("identity_mismatch", "新旧应用返回的 TikTok 账号身份不一致。", 409)
            existing = db.execute("SELECT * FROM channel_bindings WHERE tenant=? AND (channel_id=? OR account_id=?)",
                                  (tenant, channel, aid)).fetchall()
            if any(r["account_id"] != aid or r["channel_id"] != channel or r["legacy_identity"] != legacy for r in existing):
                raise AccountsError("binding_conflict", "该频道已关联其他授权，请联系管理员核对。", 409)
            db.execute("INSERT OR REPLACE INTO channel_bindings VALUES(?,?,?,?,?,?)",
                       (tenant, channel, aid, legacy, username, time.time()))
        return {"bound": True, "channel_id": channel}

    def register(self, tenant, body):
        """Allocate one stable directory ID to a verified grant without a legacy channel."""
        aid = str(body.get("account_id") or "")
        with self.app.lock(aid), self.app.db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM accounts WHERE id=? AND tenant_key=? AND client_id=?",
                             (aid, tenant, self.app.client_id)).fetchone()
            username = handle(body.get("verified_username"))
            if (not row or handle(row["username"]) != username or not row["verified"] or row["last_error"]
                    or row["disconnected"] or not row["token"]):
                raise AccountsError("identity_mismatch", "后台账号身份或授权状态已变化。", 409)
            existing = db.execute("SELECT channel_id FROM channel_bindings WHERE tenant=? AND account_id=?",
                                  (tenant, aid)).fetchone()
            if existing:
                return {"channel_id": existing["channel_id"]}
            # Numeric IDs are required by existing settings, publisher and history routes.
            start = 8000000000000
            last = db.execute("SELECT max(CAST(channel_id AS INTEGER)) FROM channel_bindings "
                              "WHERE legacy_identity=''").fetchone()[0]
            channel = str(max(start, last or 0) + 1)
            db.execute("INSERT INTO channel_bindings VALUES(?,?,?,?,?,?)",
                       (tenant, channel, aid, "", username, time.time()))
        return {"channel_id": channel}

    def account(self, tenant, body):
        channel, aid = str(body.get("channel_id") or ""), str(body.get("account_id") or "")
        with self.app.db() as db:
            row = db.execute("""SELECT a.* FROM channel_bindings b JOIN accounts a ON a.id=b.account_id
                WHERE b.tenant=? AND b.channel_id=? AND b.account_id=? AND a.tenant_key=? AND a.client_id=?""",
                (tenant, channel, aid, tenant, self.app.client_id)).fetchone()
        if not row:
            raise AccountsError("channel_binding_missing", "频道的后台授权需要重新核对。", 409)
        return dict(row)

    def creator(self, tenant, body):
        row = self.account(tenant, body)
        with self.app.lock(row["id"]):
            # Read the latest encrypted grant under the refresh lock.
            row = self.account(tenant, body)
            grant = self.app.usable_grant(row)
            if "video.publish" not in self.app.grant_scopes(grant):
                raise AccountsError("publish_scope_missing", "请通过新后台重新授权视频发布权限。", 409)
            data = self.app.client.call("business/video/settings/", token=grant["access_token"],
                                       params={"business_id": row["open_id"]})
        if body.get("require_duration"):
            duration = data.get("max_video_post_duration_sec")
            if type(duration) not in (int, float) or duration <= 0:
                raise AccountsError("duration_unavailable", "TikTok 未返回有效的账号时长上限，请稍后重试。", 502)
        return {"creator_username": row["username"], "creator_nickname": row["display_name"],
                "creator_avatar_url": "", "privacy_level_options": ["PUBLIC_TO_EVERYONE"],
                "comment_disabled": data.get("comment_disabled", True),
                "duet_disabled": data.get("duet_disabled", True),
                "stitch_disabled": data.get("stitch_disabled", True),
                "max_video_post_duration_sec": min(600, int(data.get("max_video_post_duration_sec") or 600))}

    def receipt(self, tenant, job):
        with self.app.db() as db:
            row = db.execute("SELECT * FROM channel_publish_receipts WHERE tenant=? AND job_id=?", (tenant, job)).fetchone()
        return dict(row) if row else None

    @staticmethod
    def result(row):
        return {"job_id": row["job_id"], "source_account_id": row["channel_id"],
                "publish_id": row["publish_id"], "state": row["state"],
                "status": json.loads(row["result"]), "error": row["error"],
                "unknown_outcome": row["state"] == "unknown"}

    def publish(self, tenant, body):
        job = str(body.get("job_id") or "")
        if not re.fullmatch(r"[A-Za-z0-9_.:-]{1,180}", job):
            raise AccountsError("invalid_job", "发布任务编号无效。")
        policy = body.get("queue") or {}
        if policy.get("privacy_level") != "PUBLIC_TO_EVERYONE":
            raise AccountsError("public_policy_required", "新应用当前支持公开发布，请先确认观看范围。", 409)
        url = str(body.get("video_url") or "")
        # Prepared files are immutable content-addressed outputs of the existing GPU pipeline.
        if not re.fullmatch(r"https://socialkit-cdn\.yingliang\.tech/ads-ai/tt-post-prepared/[0-9a-f]{2}/[0-9a-f]{64}\.mp4", url):
            raise AccountsError("prepared_media_required", "请使用已完成处理的发布视频。", 409)
        sha = str(body.get("sha256") or "")
        if not re.fullmatch(r"[0-9a-f]{64}", sha) or not url.endswith('/' + sha + '.mp4'):
            raise AccountsError("prepared_media_mismatch", "视频校验值与发布地址不一致。", 409)
        caption = str(policy.get("caption") or "")
        if not caption or len(caption.encode("utf-16-le")) // 2 > 2200:
            raise AccountsError("invalid_caption", "视频文案为空或超过 2200 字符。")
        flags = ("allow_comment", "allow_duet", "allow_stitch", "brand_content_toggle", "brand_organic_toggle", "is_aigc")
        if any(type(policy.get(k)) is not bool for k in flags):
            raise AccountsError("invalid_policy", "请核对发布设置。")
        post = {"caption": caption, "disable_comment": not policy["allow_comment"],
                "disable_duet": not policy["allow_duet"], "disable_stitch": not policy["allow_stitch"],
                "is_branded_content": policy["brand_content_toggle"], "is_brand_organic": policy["brand_organic_toggle"],
                "is_ai_generated": policy["is_aigc"]}
        fingerprint = hashlib.sha256(json.dumps([body["account_id"], body["channel_id"], url, sha, post], sort_keys=True).encode()).hexdigest()
        with self.app.lock("publish:" + tenant + ":" + job):
            old = self.receipt(tenant, job)
            if old:
                if old["fingerprint"] != fingerprint:
                    raise AccountsError("publish_identity_conflict", "原发布任务的账号或内容发生变化。", 409)
                return self.result(old)
            info = self.creator(tenant, body)
            for allowed, disabled in (("allow_comment", "comment_disabled"), ("allow_duet", "duet_disabled"), ("allow_stitch", "stitch_disabled")):
                if policy[allowed] and info[disabled]:
                    raise AccountsError("creator_setting_changed", "账号互动权限发生变化，请核对发布设置。", 409)
            if not 0 < float(body.get("duration") or 0) <= info["max_video_post_duration_sec"]:
                raise AccountsError("video_duration_unsupported", "视频时长超过此账号当前可发布上限。", 409)
            row = self.account(tenant, body)
            with self.app.lock(row["id"]):
                row = self.account(tenant, body)
                grant = self.app.usable_grant(row)
                now = time.time()
                # Commit before the external write. A crash or timeout can never resend this job.
                with self.app.db() as db:
                    db.execute("INSERT INTO channel_publish_receipts(tenant,job_id,channel_id,account_id,fingerprint,state,created,updated) VALUES(?,?,?,?,?,'unknown',?,?)",
                               (tenant, job, body["channel_id"], row["id"], fingerprint, now, now))
                try:
                    data = self.app.client.call("business/video/publish/", token=grant["access_token"],
                                               body={"business_id": row["open_id"], "video_url": url, "post_info": post})
                    publish_id = str(data.get("share_id") or "")
                    if not publish_id:
                        raise AccountsError("publish_receipt_missing", "平台未返回发布回执，需核对原任务。", 502)
                    with self.app.db() as db:
                        db.execute("UPDATE channel_publish_receipts SET publish_id=?,state='reconciling',updated=? WHERE tenant=? AND job_id=?",
                                   (publish_id, time.time(), tenant, job))
                except AccountsError as exc:
                    state = "failed" if exc.code == "tiktok_api_error" else "unknown"
                    with self.app.db() as db:
                        db.execute("UPDATE channel_publish_receipts SET state=?,error=?,updated=? WHERE tenant=? AND job_id=?",
                                   (state, exc.code, time.time(), tenant, job))
                except Exception:
                    # Do not expose transport details or erase the durable unknown outcome.
                    pass
            return self.result(self.receipt(tenant, job))

    def reconcile(self, tenant, body):
        job = str(body.get("job_id") or "")
        receipt = self.receipt(tenant, job)
        if not receipt or (receipt["channel_id"], receipt["account_id"]) != (body.get("channel_id"), body.get("account_id")):
            raise AccountsError("receipt_not_found", "找不到该账号的原发布回执。", 409)
        if not receipt["publish_id"]:
            return self.result(receipt)
        if body.get("publish_id") and body["publish_id"] != receipt["publish_id"]:
            raise AccountsError("receipt_mismatch", "发布回执不一致。", 409)
        row = self.account(tenant, body)
        with self.app.lock(row["id"]):
            grant = self.app.usable_grant(self.account(tenant, body))
            data = self.app.client.call("business/publish/status/", token=grant["access_token"],
                                       params={"business_id": row["open_id"], "publish_id": receipt["publish_id"]})
        state = {"PUBLISH_COMPLETE": "published", "FAILED": "failed"}.get(data.get("status"), "reconciling")
        # Only public receipt fields, never access grants or transport data, are retained.
        public = {"status": data.get("status"), "post_ids": [str(x) for x in data.get("post_ids", []) if re.fullmatch(r"[1-9][0-9]{0,19}", str(x))]}
        with self.app.db() as db:
            db.execute("UPDATE channel_publish_receipts SET state=?,result=?,updated=? WHERE tenant=? AND job_id=?",
                       (state, json.dumps(public), time.time(), tenant, job))
        return self.result(self.receipt(tenant, job))

    def dispatch(self, path, body):
        tenant = str(body.get("tenant") or "")
        if not tenant or len(tenant) > 255:
            raise AccountsError("tenant_required", "后台租户身份无效。", 403)
        if path == "/internal/channels/status":
            return self.status(tenant)
        methods = {"bind": self.bind, "register": self.register, "creator": self.creator,
                   "publish": self.publish, "reconcile": self.reconcile}
        method = methods.get(path.rsplit("/", 1)[-1])
        if not method:
            raise AccountsError("not_found", "接口不存在。", 404)
        return method(tenant, body)
