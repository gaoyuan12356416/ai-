"""Public creator workspace. Production and sandbox run as separate instances."""

import hashlib
import json
import os
import re
import secrets
import sqlite3
import threading
import time
from contextlib import closing
from urllib.parse import urlencode

import requests
from cryptography.fernet import Fernet
from flask import Flask, g, jsonify, redirect, render_template, request, session
from tiktok import InitRejected, Problem, TikTok, post_settings, validate_upload_url
from werkzeug.exceptions import HTTPException
from werkzeug.security import check_password_hash, generate_password_hash

SCHEMA = """
CREATE TABLE IF NOT EXISTS member(id INTEGER PRIMARY KEY, name TEXT UNIQUE NOT NULL, password TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS login(id TEXT PRIMARY KEY, member INTEGER NOT NULL, expires INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS state(id TEXT PRIMARY KEY, login TEXT NOT NULL, expires INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS account(id TEXT PRIMARY KEY, member INTEGER NOT NULL, app TEXT NOT NULL, open_id TEXT NOT NULL,
 grant_data BLOB NOT NULL, expires INTEGER NOT NULL, label TEXT NOT NULL, UNIQUE(app,open_id));
CREATE TABLE IF NOT EXISTS caption(id INTEGER PRIMARY KEY, member INTEGER NOT NULL, text TEXT NOT NULL, UNIQUE(member,text));
CREATE TABLE IF NOT EXISTS job(id TEXT PRIMARY KEY, account TEXT NOT NULL, member INTEGER NOT NULL, intent TEXT NOT NULL,
 username TEXT NOT NULL, privacy TEXT NOT NULL, created INTEGER NOT NULL, size INTEGER NOT NULL, chunk INTEGER NOT NULL,
 mime TEXT NOT NULL, offset INTEGER NOT NULL DEFAULT 0, publish_id TEXT, upload_url BLOB, status TEXT NOT NULL,
 UNIQUE(member,intent,account));
"""


def make_app(config=None):
    app = Flask(__name__)
    config = dict(os.environ if config is None else config)
    base = config["STUDIO_BASE"]
    origin = config.get("STUDIO_ORIGIN", "https://ai.yingliangads.com")
    api = TikTok(
        config.get("STUDIO_CLIENT_KEY", ""),
        config.get("STUDIO_CLIENT_SECRET", ""),
        origin + base + "callback",
    )
    cipher = Fernet(config["STUDIO_ENCRYPTION_KEY"].encode())
    staging = base == "/creators-sandbox/"
    private_only = staging or config.get("STUDIO_AUDITED", "") != "1"
    dbfile = config["STUDIO_DATABASE"]
    app.config.update(
        SECRET_KEY=config["STUDIO_SESSION_KEY"],
        SESSION_COOKIE_NAME="__Secure-yl-" + base.strip("/"),
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SECURE=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_PATH=base,
        MAX_CONTENT_LENGTH=13 * 1024 * 1024,
    )
    with closing(sqlite3.connect(dbfile)) as connection:
        connection.execute("PRAGMA journal_mode=WAL")
        connection.executescript(SCHEMA)
    locks = [threading.RLock() for _ in range(61)]

    def lock(key):
        return locks[hash(key) % len(locks)]

    def db():
        if "db" not in g:
            g.db = sqlite3.connect(dbfile, timeout=12)
            g.db.row_factory = sqlite3.Row
        return g.db

    @app.teardown_appcontext
    def close(_):
        if "db" in g:
            g.db.close()

    def one(sql, *args):
        return db().execute(sql, args).fetchone()

    def write(sql, *args):
        with db():
            return db().execute(sql, args).rowcount

    def who():
        row = one(
            "SELECT member FROM login WHERE id=? AND expires>?",
            session.get("login", ""),
            time.time(),
        )
        return row["member"] if row else None

    def member():
        uid = who()
        if uid is None:
            raise Problem("请先登录创作者工作台。", 401)
        return uid

    @app.before_request
    def check_request():
        if request.method not in ("GET", "HEAD", "OPTIONS"):
            if (
                request.headers.get("Origin") != origin
                or request.headers.get("X-Studio-Request") != "1"
            ):
                raise Problem("请在创作者工作台内完成此操作。", 403)
            if not request.path.endswith("/chunk"):
                if (
                    request.content_length is None
                    or request.content_length > 16384
                    or not request.is_json
                ):
                    raise Problem("请求格式无效。", 400)
                if not isinstance(request.get_json(), dict):
                    raise Problem("请求格式无效。", 400)

    @app.after_request
    def headers(response):
        response.headers.update(
            {
                "Cache-Control": "no-store",
                "Referrer-Policy": "no-referrer",
                "X-Content-Type-Options": "nosniff",
                "X-Frame-Options": "DENY",
                "Content-Security-Policy": "default-src 'self'; media-src 'self' blob:; img-src 'self' data:; "
                "script-src 'self'; style-src 'self'; frame-ancestors 'none'; object-src 'none'; base-uri 'self'; form-action 'self'",
            }
        )
        return response

    @app.errorhandler(Problem)
    def expected(exc):
        return jsonify(message=str(exc)), exc.status

    @app.errorhandler(Exception)
    def error(exc):
        if isinstance(exc, HTTPException):
            return jsonify(message=exc.name), exc.code
        app.logger.error("Creator workspace error (%s)", type(exc).__name__)
        return jsonify(message="服务暂时无法处理该请求。请刷新记录查看状态。"), 500

    @app.get("/")
    def home():
        return render_template("index.html", base=base, staging=staging)

    @app.get("/privacy")
    @app.get("/terms")
    def legal():
        return render_template(
            "legal.html", base=base, privacy=request.path == "/privacy"
        )

    @app.get("/api/me")
    def me():
        uid = who()
        return jsonify(
            name=one("SELECT name FROM member WHERE id=?", uid)["name"] if uid else "",
            ready=api.ready,
            private_only=private_only,
        )

    @app.post("/api/auth/<mode>")
    def auth(mode):
        if mode == "logout":
            write("DELETE FROM login WHERE id=?", session.get("login", ""))
            session.clear()
            return jsonify(ok=True)
        body = request.get_json()
        name = str(body.get("name", "")).strip().lower()
        password = body.get("password", "")
        if (
            not re.fullmatch(r"[a-z0-9_.-]{3,48}", name)
            or not isinstance(password, str)
            or not 10 <= len(password) <= 160
        ):
            raise Problem(
                "用户名需为 3 至 48 个英文字母、数字、点、横线或下划线。密码需为 10 至 160 个字符。"
            )
        if mode == "register":
            if body.get("terms") is not True:
                raise Problem("请先阅读并同意服务条款。")
            try:
                write(
                    "INSERT INTO member(name,password) VALUES(?,?)",
                    name,
                    generate_password_hash(password, method="pbkdf2:sha256:600000"),
                )
            except sqlite3.IntegrityError:
                raise Problem("该用户名已被使用。", 409) from None
        elif mode != "login":
            raise Problem("操作不存在。", 404)
        row = one("SELECT id,password FROM member WHERE name=?", name)
        if not row or (
            mode == "login" and not check_password_hash(row["password"], password)
        ):
            raise Problem("用户名或密码错误。", 401)
        sid = secrets.token_urlsafe(32)
        now = int(time.time())
        with db():
            db().execute(
                "DELETE FROM login WHERE expires<=? OR id=?",
                (now, session.get("login", "")),
            )
            db().execute("DELETE FROM state WHERE expires<=?", (now,))
            db().execute(
                "INSERT INTO login VALUES(?,?,?)", (sid, row["id"], now + 86400)
            )
        session.clear()
        session["login"] = sid
        return jsonify(ok=True)

    @app.route("/api/captions", methods=["GET", "POST"])
    def captions():
        uid = member()
        if request.method == "POST":
            value = request.get_json().get("text")
            if (
                not isinstance(value, str)
                or not 0 < len(value.strip().encode("utf-16-le")) <= 4400
            ):
                raise Problem("请输入 1 至 2200 字的文案。")
            with db():
                db().execute("BEGIN IMMEDIATE")
                if (
                    one("SELECT count(*) AS n FROM caption WHERE member=?", uid)["n"]
                    >= 100
                ):
                    raise Problem("文案库最多保存 100 条。")
                db().execute(
                    "INSERT OR IGNORE INTO caption(member,text) VALUES(?,?)",
                    (uid, value.strip()),
                )
        return jsonify(
            [
                dict(r)
                for r in db().execute(
                    "SELECT id,text FROM caption WHERE member=? ORDER BY id DESC",
                    (uid,),
                )
            ]
        )

    @app.post("/api/connect")
    def connect():
        member()
        state = secrets.token_urlsafe(32)
        url = api.authorize(state)
        write(
            "INSERT INTO state VALUES(?,?,?)",
            hashlib.sha256(state.encode()).hexdigest(),
            session["login"],
            int(time.time()) + 600,
        )
        return jsonify(url=url)

    def seal(grant):
        if (
            not isinstance(grant, dict)
            or not all(
                isinstance(grant.get(k), str) and grant[k]
                for k in ("open_id", "access_token", "refresh_token", "scope")
            )
            or "video.publish" not in grant["scope"].split(",")
            or type(grant.get("expires_in")) is not int
            or grant["expires_in"] <= 0
        ):
            raise Problem("授权缺少 video.publish 权限或已失效。", 403)
        return cipher.encrypt(json.dumps(grant).encode()), int(time.time()) + grant[
            "expires_in"
        ]

    @app.get("/callback")
    def callback():
        try:
            uid = member()
            state = hashlib.sha256(request.args.get("state", "").encode()).hexdigest()
            if (
                write(
                    "DELETE FROM state WHERE id=? AND login=? AND expires>?",
                    state,
                    session["login"],
                    time.time(),
                )
                != 1
            ):
                raise Problem("授权请求已过期，请从工作台重新连接。")
            if not request.args.get("code") or request.args.get("error"):
                raise Problem("已取消 TikTok 授权。")
            grant = api.grant(
                grant_type="authorization_code",
                code=request.args["code"],
                redirect_uri=api.callback,
            )
            encrypted, expiry = seal(grant)
            with db():
                db().execute("BEGIN IMMEDIATE")
                row = one(
                    "SELECT member FROM account WHERE app=? AND open_id=?",
                    api.key,
                    grant["open_id"],
                )
                if row and row["member"] != uid:
                    raise Problem(
                        "此账号已连接其他工作台，请先从原工作台解除连接。", 409
                    )
                db().execute(
                    """INSERT INTO account VALUES(?,?,?,?,?,?,?) ON CONFLICT(app,open_id) DO UPDATE SET
                    grant_data=excluded.grant_data,expires=excluded.expires""",
                    (
                        secrets.token_hex(12),
                        uid,
                        api.key,
                        grant["open_id"],
                        encrypted,
                        expiry,
                        "已授权账号",
                    ),
                )
            msg = "TikTok 授权成功。请选择账号读取当前设置。"
        except Problem as exc:
            msg = str(exc)
        return redirect(base + "?" + urlencode({"notice": msg}))

    def account(aid):
        row = one(
            "SELECT * FROM account WHERE id=? AND member=? AND app=?",
            aid,
            member(),
            api.key,
        )
        if not row:
            raise Problem("找不到你授权的这个账号。", 404)
        return row

    def access(row):
        grant = json.loads(cipher.decrypt(row["grant_data"]))
        if row["expires"] < time.time() + 120:
            grant = api.grant(
                grant_type="refresh_token", refresh_token=grant["refresh_token"]
            )
            encrypted, expiry = seal(grant)
            if grant["open_id"] != row["open_id"]:
                raise Problem("续期账号不匹配。", 502)
            write(
                "UPDATE account SET grant_data=?,expires=? WHERE id=?",
                encrypted,
                expiry,
                row["id"],
            )
        return grant["access_token"]

    @app.get("/api/accounts")
    def accounts():
        return jsonify(
            [
                dict(r)
                for r in db().execute(
                    "SELECT id,label FROM account WHERE member=? AND app=? ORDER BY rowid",
                    (member(), api.key),
                )
            ]
        )

    @app.get("/api/accounts/<aid>/info")
    def info(aid):
        with lock(aid):
            data = api.creator(access(account(aid)))
            write(
                "UPDATE account SET label=? WHERE id=?",
                "@" + data["creator_username"],
                aid,
            )
        return jsonify(data)

    @app.post("/api/accounts/<aid>/unlink")
    def unlink(aid):
        with lock(aid):
            api.revoke(access(account(aid)))
            write("DELETE FROM account WHERE id=?", aid)
        return jsonify(ok=True)

    @app.post("/api/accounts/<aid>/posts")
    def initialize(aid):
        body = request.get_json()
        intent = body.get("intent")
        if not isinstance(intent, str) or not re.fullmatch(r"[0-9a-f-]{36}", intent):
            raise Problem("发布请求编号无效。")
        with lock(aid):
            row = account(aid)
            existing = one(
                "SELECT id,status FROM job WHERE member=? AND account=? AND intent=?",
                row["member"],
                aid,
                intent,
            )
            if existing:
                return jsonify(id=existing["id"], reused=True)
            token = access(row)
            creator = api.creator(token)
            if body.get("username") != creator["creator_username"]:
                raise Problem("账号身份已改变，请重新选择。", 409)
            payload = post_settings(creator, body, private_only)
            jobid = secrets.token_hex(16)
            write(
                """INSERT INTO job(id,account,member,intent,username,privacy,created,size,chunk,mime,status)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                jobid,
                aid,
                row["member"],
                intent,
                creator["creator_username"],
                body["privacy"],
                int(time.time()),
                body["size"],
                payload["source_info"]["chunk_size"],
                body["mime"],
                "INITIALIZING",
            )
            try:
                data = api.call("post/publish/video/init/", token=token, body=payload)
                if not isinstance(data["publish_id"], str) or not data["publish_id"]:
                    raise ValueError()
            except InitRejected:
                write("UPDATE job SET status='INIT_REJECTED' WHERE id=?", jobid)
                raise
            except Exception:
                write("UPDATE job SET status='INIT_UNCONFIRMED' WHERE id=?", jobid)
                raise
            write(
                "UPDATE job SET publish_id=?,status='UPLOAD_BLOCKED' WHERE id=?",
                data["publish_id"],
                jobid,
            )
            upload = validate_upload_url(data["upload_url"])
            write(
                "UPDATE job SET upload_url=?,status='UPLOADING' WHERE id=?",
                cipher.encrypt(upload.encode()),
                jobid,
            )
            return jsonify(id=jobid, chunk=payload["source_info"]["chunk_size"])

    def job(jid):
        row = one("SELECT * FROM job WHERE id=? AND member=?", jid, member())
        if not row:
            raise Problem("找不到此发布记录。", 404)
        return row

    @app.put("/api/posts/<jid>/chunk")
    def chunk(jid):
        with lock(jid):
            row = job(jid)
            account(row["account"])
            start, size, step = row["offset"], row["size"], row["chunk"]
            length = size - start if size - start < step * 2 else step
            content_range = f"bytes {start}-{start + length - 1}/{size}"
            if (
                row["status"] != "UPLOADING"
                or time.time() > row["created"] + 3600
                or request.headers.get("Content-Range") != content_range
                or length != request.content_length
            ):
                raise Problem("分片位置或上传状态已改变，请刷新发布记录。", 409)
            url = validate_upload_url(cipher.decrypt(row["upload_url"]).decode())
            try:
                response = requests.put(
                    url,
                    data=request.get_data(cache=False),
                    timeout=(6, 90),
                    allow_redirects=False,
                    headers={
                        "Content-Range": content_range,
                        "Content-Type": row["mime"],
                    },
                )
                if response.status_code != (201 if start + length == size else 206):
                    raise Problem("TikTok 未确认接收分片，请查看发布记录。", 502)
            except (Problem, requests.RequestException):
                write("UPDATE job SET status='TRANSFER_UNCONFIRMED' WHERE id=?", jid)
                raise Problem("分片回执未确认，请查看发布记录。", 502) from None
            done = start + length == size
            write(
                "UPDATE job SET offset=?,status=?,upload_url=? WHERE id=?",
                start + length,
                "PROCESSING" if done else "UPLOADING",
                None if done else row["upload_url"],
                jid,
            )
            return jsonify(offset=start + length)

    @app.get("/api/posts")
    def posts():
        return jsonify(
            [
                dict(r)
                for r in db().execute(
                    """SELECT id,username,privacy,created,status FROM job
                        WHERE member=? ORDER BY created DESC,rowid DESC LIMIT 50""",
                    (member(),),
                )
            ]
        )

    @app.get("/api/posts/<jid>/status")
    def status(jid):
        row = job(jid)
        if not row["publish_id"] or row["status"] in ("PUBLISH_COMPLETE", "FAILED"):
            return jsonify(status=row["status"])
        with lock(row["account"]):
            result = api.call(
                "post/publish/status/fetch/",
                token=access(account(row["account"])),
                body={"publish_id": row["publish_id"]},
            )
        status = result.get("status")
        if status in ("PUBLISH_COMPLETE", "FAILED"):
            write("UPDATE job SET status=?,upload_url=NULL WHERE id=?", status, jid)
        return jsonify(status=status, reason=result.get("fail_reason", ""))

    return app
