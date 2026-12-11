"""Personal Business API publishing. Only an explicitly confirmed batch can enter the worker."""

import hashlib
import json
import math
import re
import secrets
import threading
import time
from urllib.request import ProxyHandler, Request, build_opener

from .errors import AccountsError
from .service import NoRedirect, actor_identity

CDN = "https://socialkit-cdn.yingliang.tech/ads-ai/tt-post-prepared/"
FLAGS = (
    "allow_comment",
    "allow_duet",
    "allow_stitch",
    "brand_content_toggle",
    "brand_organic_toggle",
    "is_aigc",
)
TERMINAL = {"published", "failed", "unknown"}


class ManualPublishing:
    def __init__(self, app):
        self.app = app
        self.wake = threading.Event()
        with app.db() as db:
            db.executescript("""
              CREATE TABLE IF NOT EXISTS manual_media(
                id TEXT PRIMARY KEY,tenant TEXT NOT NULL,owner TEXT NOT NULL,name TEXT NOT NULL,
                sha TEXT NOT NULL,seconds REAL NOT NULL,created REAL NOT NULL,UNIQUE(tenant,owner,sha));
              CREATE TABLE IF NOT EXISTS manual_batches(
                id TEXT PRIMARY KEY,tenant TEXT NOT NULL,owner TEXT NOT NULL,request_key TEXT NOT NULL,
                fingerprint TEXT NOT NULL,media TEXT NOT NULL,policy TEXT NOT NULL,created REAL NOT NULL,
                UNIQUE(tenant,owner,request_key));
              CREATE TABLE IF NOT EXISTS manual_targets(
                batch TEXT NOT NULL,account TEXT NOT NULL,channel TEXT NOT NULL,username TEXT NOT NULL,
                state TEXT NOT NULL,error TEXT NOT NULL DEFAULT '',updated REAL NOT NULL,
                PRIMARY KEY(batch,account));
              CREATE INDEX IF NOT EXISTS manual_targets_work ON manual_targets(state,updated);
            """)

    def media(self, actor, mid):
        with self.app.db() as db:
            row = db.execute(
                "SELECT * FROM manual_media WHERE id=? AND tenant=? AND owner=?",
                (mid, *actor_identity(actor)),
            ).fetchone()
        if not row:
            raise AccountsError("media_missing", "该素材不存在或不属于当前用户。", 404)
        return dict(row)

    def add_media(self, actor, data):
        # Only the authenticated main API supplies this verified metadata.
        sha = str(data.get("sha", ""))
        seconds = float(data.get("seconds", 0))
        name = str(data.get("name") or "").strip()[:240]
        if not re.fullmatch("[a-f0-9]{64}", sha) or not math.isfinite(seconds) or seconds <= 0 or not name:
            raise AccountsError("invalid_media", "视频文件或时长无效。")
        who = actor_identity(actor)
        with self.app.db() as db:
            db.execute(
                "INSERT OR IGNORE INTO manual_media VALUES(?,?,?,?,?,?,?)",
                (secrets.token_hex(16), *who, name, sha, seconds, time.time()),
            )
            row = db.execute(
                "SELECT id,name,seconds FROM manual_media WHERE tenant=? AND owner=? AND sha=?", (*who, sha)
            ).fetchone()
        return dict(row)

    def binding(self, actor, aid):
        row = self.app.account(actor, aid)
        if row["disconnected"] or not row["token"] or "video.publish" not in json.loads(row["scopes"]):
            raise AccountsError("reauth_required", "请重新授权该账号的视频发布权限。", 409)
        with self.app.db() as db:
            b = db.execute(
                "SELECT channel_id,legacy_identity FROM channel_bindings WHERE tenant=? AND account_id=?",
                (actor_identity(actor)[0], aid),
            ).fetchone()
        if not b:
            raise AccountsError("binding_missing", "账号正在关联频道，请先在账号授权页校验状态。", 409)
        return {
            "channel_id": b["channel_id"],
            "account_id": aid,
            "native_channel": not b["legacy_identity"],
            "display_name": row["display_name"],
            "username": row["username"],
        }

    def check_restrictions(self, binding):
        req = Request(
            "http://127.0.0.1:18920/internal/tt-manual-account-check",
            data=json.dumps(binding).encode(),
            headers={
                "Content-Type": "application/json",
                "Authorization": "Bearer " + self.app.publisher_token,
            },
        )
        try:
            with build_opener(ProxyHandler({}), NoRedirect()).open(req, timeout=32) as res:
                allowed = json.load(res)["allowed"]
        except (OSError, KeyError, ValueError):
            raise AccountsError(
                "restriction_unavailable", "暂时无法确认频道发布状态，请稍后重试。", 503
            ) from None
        if allowed is not True:
            raise AccountsError("channel_restricted", "该频道当前已停用或限制发布。", 409)

    @staticmethod
    def check_media(media):
        sha = media["sha"]
        url = CDN + sha[:2] + "/" + sha + ".mp4"
        try:
            with build_opener(ProxyHandler({}), NoRedirect()).open(
                Request(url, method="HEAD"), timeout=8
            ) as res:
                if int(res.headers.get("Content-Length", "0")) <= 0:
                    raise ValueError()
        except (OSError, ValueError):
            raise AccountsError(
                "media_unavailable", "视频暂时无法从素材服务器读取，请重新导入或稍后再试。", 503
            ) from None

    def preview(self, actor, data):
        media = self.media(actor, data["media"])
        aid = data["account"]
        with self.app.lock(aid):
            binding = self.binding(actor, aid)
            self.check_restrictions(binding)
            info = self.app.channels.creator(actor_identity(actor)[0], dict(binding, require_duration=True))
        limit = info["max_video_post_duration_sec"]
        if media["seconds"] <= limit:
            self.check_media(media)
        return {
            "account": aid,
            "username": binding["username"],
            "settings": info,
            "allowed": media["seconds"] <= limit,
            "seconds": media["seconds"],
            "limit": limit,
        }

    def submit(self, actor, data):
        who = actor_identity(actor)
        media = self.media(actor, data["media"])
        key = str(data.get("request_key") or "")
        ids = data.get("accounts")
        if (
            not re.fullmatch("[a-zA-Z0-9_-]{16,80}", key)
            or not isinstance(ids, list)
            or not ids
            or not all(isinstance(a, str) and re.fullmatch("tt_[a-f0-9]{24}", a) for a in ids)
        ):
            raise AccountsError("invalid_batch", "请选择要发布的账号。")
        ids = sorted(set(ids))
        policy = data.get("policy") or {}
        if data.get("consent") is not True or policy.get("privacy_level") != "PUBLIC_TO_EVERYONE":
            raise AccountsError("consent_required", "请核对所选账号并确认公开发布。")
        caption = policy.get("caption")
        if (
            not isinstance(caption, str)
            or not caption.strip()
            or len(caption.encode("utf-16-le")) // 2 > 2200
        ):
            raise AccountsError("invalid_caption", "文案须为 1 至 2200 字符。")
        if any(type(policy.get(k)) is not bool for k in FLAGS):
            raise AccountsError("invalid_policy", "请完整确认发布设置。")
        policy = {k: policy[k] for k in ("caption", "privacy_level", *FLAGS)}
        encoded = json.dumps(policy, sort_keys=True)
        fp = hashlib.sha256(json.dumps([media["id"], ids, encoded]).encode()).hexdigest()
        with self.app.db() as db:
            existing = db.execute(
                "SELECT id,fingerprint FROM manual_batches WHERE tenant=? AND owner=? AND request_key=?",
                (*who, key),
            ).fetchone()
        if existing:
            if existing["fingerprint"] != fp:
                raise AccountsError("batch_conflict", "这次确认已用于其他内容，请刷新记录。", 409)
            return self.detail(actor, existing["id"])
        bindings = [self.binding(actor, aid) for aid in ids]
        batch, now = secrets.token_hex(16), time.time()
        with self.app.db() as db:
            db.execute("BEGIN IMMEDIATE")
            old = db.execute(
                "SELECT id,fingerprint FROM manual_batches WHERE tenant=? AND owner=? AND request_key=?",
                (*who, key),
            ).fetchone()
            if old:
                if old["fingerprint"] != fp:
                    raise AccountsError("batch_conflict", "确认内容有变化。", 409)
                batch = old["id"]
            else:
                db.execute(
                    "INSERT INTO manual_batches VALUES(?,?,?,?,?,?,?,?)",
                    (batch, *who, key, fp, media["id"], encoded, now),
                )
                for b in bindings:
                    pending = db.execute(
                        """SELECT 1 FROM manual_targets t JOIN manual_batches b ON b.id=t.batch
                        WHERE b.tenant=? AND b.owner=? AND b.media=? AND t.account=?
                        AND t.state IN ('queued','sending','reconciling','unknown') LIMIT 1""",
                        (*who, media["id"], b["account_id"]),
                    ).fetchone()
                    if pending:
                        raise AccountsError(
                            "previous_pending", "该账号已有相同素材待核对，请先查看原记录。", 409
                        )
                    db.execute(
                        "INSERT INTO manual_targets VALUES(?,?,?,?,?,'',?)",
                        (batch, b["account_id"], b["channel_id"], b["username"], "queued", now),
                    )
                self.app.event(db, batch, "manual_batch_confirmed", actor)
        self.wake.set()
        return self.detail(actor, batch)

    @staticmethod
    def job(batch, aid):
        return "manual." + batch + "." + aid

    def detail(self, actor, batch):
        with self.app.db() as db:
            row = db.execute(
                """SELECT b.id,b.created,b.policy,m.name FROM manual_batches b JOIN manual_media m ON m.id=b.media
                WHERE b.id=? AND b.tenant=? AND b.owner=?""",
                (batch, *actor_identity(actor)),
            ).fetchone()
            if not row:
                raise AccountsError("batch_missing", "没有该批次。", 404)
            targets = db.execute(
                "SELECT account,username,state,error FROM manual_targets WHERE batch=? ORDER BY username",
                (batch,),
            ).fetchall()
        items = []
        for target in targets:
            item = dict(target)
            receipt = self.app.channels.receipt(actor_identity(actor)[0], self.job(batch, item["account"]))
            if receipt:
                item.update(
                    publish_id=receipt["publish_id"],
                    post_ids=json.loads(receipt["result"]).get("post_ids", []),
                )
            items.append(item)
        return {
            "id": batch,
            "created": row["created"],
            "name": row["name"],
            "caption": json.loads(row["policy"])["caption"],
            "items": items,
        }

    def home(self, actor):
        who = actor_identity(actor)
        with self.app.db() as db:
            media = [
                dict(r)
                for r in db.execute(
                    "SELECT id,name,seconds,sha FROM manual_media WHERE tenant=? AND owner=? ORDER BY created DESC",
                    who,
                )
            ]
            history = [
                r[0]
                for r in db.execute(
                    "SELECT id FROM manual_batches WHERE tenant=? AND owner=? ORDER BY created DESC LIMIT 30",
                    who,
                )
            ]
        return {"accounts": self.app.accounts(actor)["items"], "media": media, "history": history}

    def update(self, batch, aid, state, error=""):
        with self.app.db() as db:
            db.execute(
                "UPDATE manual_targets SET state=?,error=?,updated=? WHERE batch=? AND account=?",
                (state, error, time.time(), batch, aid),
            )

    def process(self, batch, aid):
        with self.app.db() as db:
            b = db.execute(
                """SELECT b.*,t.channel,t.state FROM manual_batches b JOIN manual_targets t ON t.batch=b.id
                WHERE b.id=? AND t.account=?""",
                (batch, aid),
            ).fetchone()
        actor = {"tenant_key": b["tenant"], "user_id": b["owner"]}
        job = self.job(batch, aid)
        with self.app.lock(aid):
            receipt = self.app.channels.receipt(b["tenant"], job)
            try:
                if receipt and receipt["state"] in TERMINAL:
                    self.update(batch, aid, receipt["state"], receipt["error"])
                    return
                binding = self.binding(actor, aid)
                if binding["channel_id"] != b["channel"]:
                    raise AccountsError("binding_changed", "账号关联已变化，请核对授权。", 409)
                body = dict(binding, job_id=job, require_duration=True)
                if receipt:
                    result = self.app.channels.reconcile(b["tenant"], body)
                else:
                    if b["state"] not in ("queued", "sending"):
                        self.update(batch, aid, "unknown", "找不到原回执，需人工核对。")
                        return
                    self.check_restrictions(binding)
                    media = self.media(actor, b["media"])
                    self.check_media(media)
                    sha = media["sha"]
                    self.update(batch, aid, "sending")
                    result = self.app.channels.publish(
                        b["tenant"],
                        dict(
                            body,
                            queue=json.loads(b["policy"]),
                            video_url=CDN + sha[:2] + "/" + sha + ".mp4",
                            sha256=sha,
                            duration=media["seconds"],
                        ),
                    )
                self.update(batch, aid, result["state"], result.get("error", ""))
            except Exception as exc:
                # An accepted write can only be polled. Its original durable receipt is authoritative.
                receipt = self.app.channels.receipt(b["tenant"], job)
                state = receipt["state"] if receipt else "failed"
                self.update(
                    batch,
                    aid,
                    state,
                    exc.message if isinstance(exc, AccountsError) else "暂时无法处理，请查看发布回执。",
                )

    def work_once(self):
        with self.app.db() as db:
            target = db.execute(
                """SELECT batch,account FROM manual_targets WHERE state IN ('queued','sending')
                OR (state='reconciling' AND updated<?) ORDER BY updated LIMIT 1""",
                (time.time() - 45,),
            ).fetchone()
        if target:
            self.process(*target)
            return True
        return False

    def start_worker(self):
        def run():
            while True:
                try:
                    if self.work_once():
                        continue
                except Exception:
                    import logging

                    logging.getLogger(__name__).exception("Manual publishing worker iteration failed")
                self.wake.wait(10)
                self.wake.clear()

        threading.Thread(target=run, name="tt-manual-publish", daemon=True).start()

    def dispatch(self, action, actor, body):
        data = body.get("data") or {}
        if action == "home":
            return self.home(actor)
        if action == "add-media":
            return self.add_media(actor, data)
        if action == "preview":
            return self.preview(actor, data)
        if action == "submit":
            return self.submit(actor, data)
        if action == "detail":
            return self.detail(actor, data["batch"])
        raise AccountsError("not_found", "接口不存在。", 404)
