"""SQLite domain for authenticated browser identities. No cloud or network I/O.

All public mutations run under one IMMEDIATE transaction. Runtime helpers are
private service APIs, never dispatch targets. Credentials are decrypted only
for the internal check and launch paths.
"""
from __future__ import annotations

import csv
import hashlib
import ipaddress
import io
import json
import os
import re
import secrets
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

from .runtime import firefox_marker


class DomainError(Exception):
    def __init__(self, status, message):
        self.status = status
        self.message = message
        super().__init__(message)


def require(ok, message, status=400):
    if not ok:
        raise DomainError(status, message)


def now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def uid():
    return uuid.uuid4().hex


def string(value, limit, label, *, required=False):
    require(isinstance(value, str) and len(value) <= limit and
            not re.search(r"[\x00-\x1f\x7f]", value), f"{label}格式不正确")
    value = value.strip()
    require(value or not required, f"请填写{label}")
    return value


def integer(value, low, high, label):
    require(re.fullmatch(r"\d{1,7}", str(value)) and low <= int(value) <= high,
            f"{label}应为 {low} 到 {high} 的整数")
    return int(value)


def country(value):
    require(isinstance(value, str) and re.fullmatch(r"[a-zA-Z]{2}", value.strip()),
            "请填写两位国家码")
    return value.strip().upper()


def ip(value):
    try:
        if not isinstance(value, str) or "%" in value:
            return ""
        address = ipaddress.ip_address(value.strip())
        return str(getattr(address, "ipv4_mapped", None) or address)
    except ValueError:
        return ""


def actor_scope(actor):
    require(isinstance(actor, dict) and isinstance(actor.get("id"), str)
            and actor["id"].strip(), "请先登录", 401)
    return str(actor.get("tenant") or actor.get("tenant_id") or "default")


def admin(actor):
    return actor.get("admin") is True


def hidden():
    raise DomainError(404, "对象不存在或无权访问")


def as_json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


# Offline Chrome releases, grouped by preference. No profile identifiers in headers.
_UA_TEMPLATE = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/{} Safari/537.36")
_UA_GROUPS = tuple(
    tuple(_UA_TEMPLATE.format(version) for version in group.split())
    for group in Path(__file__).with_name("chrome_versions.txt").read_text(encoding="ascii").strip().split("\n\n")
)


def _new_ua(db):
    """Reserve via the caller's profile write in the same BEGIN IMMEDIATE."""
    used = {row[0] for row in db.execute("SELECT ua FROM profiles")}
    for group in _UA_GROUPS:
        available = [ua for ua in group if ua not in used]
        if available:
            return secrets.choice(available)
    raise DomainError(409, "可用 UA 已全部分配，请联系管理员补充 Chrome 版本")


SCHEMA = """
CREATE TABLE IF NOT EXISTS nodes(
  id TEXT PRIMARY KEY, tenant TEXT NOT NULL, name TEXT NOT NULL,
  country TEXT NOT NULL, host TEXT NOT NULL, port INTEGER NOT NULL, protocol TEXT NOT NULL DEFAULT 'http',
  enabled INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL,
  UNIQUE(tenant,host,port)
);
CREATE TABLE IF NOT EXISTS proxies(
  id TEXT PRIMARY KEY, tenant TEXT NOT NULL, node_id TEXT NOT NULL UNIQUE REFERENCES nodes(id),
  name TEXT NOT NULL, scope TEXT NOT NULL, owner_id TEXT NOT NULL, owner_name TEXT NOT NULL,
  secret BLOB NOT NULL, enabled INTEGER NOT NULL DEFAULT 1, max_bindings INTEGER NOT NULL DEFAULT 1,
  health TEXT NOT NULL DEFAULT 'pending', exit_ip TEXT NOT NULL DEFAULT '',
  confirmed_ip TEXT NOT NULL DEFAULT '', detected_country TEXT NOT NULL DEFAULT '',
  checked_at TEXT, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS profiles(
  id TEXT PRIMARY KEY, tenant TEXT NOT NULL,
  owner_id TEXT NOT NULL, owner_name TEXT NOT NULL, name TEXT NOT NULL, country TEXT NOT NULL,
  proxy_id TEXT REFERENCES proxies(id), ua TEXT NOT NULL, idle_minutes INTEGER NOT NULL,
  version INTEGER NOT NULL DEFAULT 1, state TEXT NOT NULL, detail TEXT NOT NULL DEFAULT '',
  desired TEXT NOT NULL DEFAULT 'stopped', pending TEXT, request_id TEXT,
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS profiles_owner ON profiles(tenant,owner_id);
CREATE INDEX IF NOT EXISTS profiles_proxy ON profiles(proxy_id);
CREATE INDEX IF NOT EXISTS proxies_ip ON proxies(tenant,exit_ip);
CREATE TABLE IF NOT EXISTS ip_requests(
  id TEXT PRIMARY KEY, tenant TEXT NOT NULL, profile_id TEXT NOT NULL REFERENCES profiles(id),
  profile_name TEXT NOT NULL, owner_id TEXT NOT NULL, owner_name TEXT NOT NULL,
  applicant_id TEXT NOT NULL, country TEXT NOT NULL, node_id TEXT NOT NULL REFERENCES nodes(id),
  node_name TEXT NOT NULL, status TEXT NOT NULL, reason TEXT NOT NULL DEFAULT '',
  decided_by TEXT NOT NULL DEFAULT '', decided_at TEXT, created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS requests_owner ON ip_requests(tenant,owner_id);
CREATE TABLE IF NOT EXISTS receipts(
  tenant TEXT NOT NULL, actor TEXT NOT NULL, token TEXT NOT NULL, digest TEXT NOT NULL,
  profile_id TEXT NOT NULL, request_id TEXT, PRIMARY KEY(tenant,actor,token)
);
CREATE TABLE IF NOT EXISTS audit(
  seq INTEGER PRIMARY KEY, tenant TEXT NOT NULL, actor_id TEXT NOT NULL,
  actor_name TEXT NOT NULL, action TEXT NOT NULL, target TEXT NOT NULL, detail TEXT NOT NULL,
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS audit_tenant ON audit(tenant,seq);
"""

PROXY_QUERY = """
SELECT p.*, n.host, n.port, n.protocol, n.name node_name, n.enabled node_enabled, n.country,
       (SELECT count(*) FROM profiles b WHERE b.proxy_id=p.id) bound_count,
       (p.exit_ip!='' AND EXISTS(
         SELECT 1 FROM proxies x WHERE x.tenant=p.tenant AND x.exit_ip=p.exit_ip AND x.id!=p.id
       )) duplicate_ip
FROM proxies p JOIN nodes n ON n.id=p.node_id
"""
PROFILE_QUERY = """
SELECT f.*, p.name proxy_name, p.exit_ip, p.health proxy_health, r.status request_status
FROM profiles f LEFT JOIN proxies p ON p.id=f.proxy_id
LEFT JOIN ip_requests r ON r.id=f.request_id
"""


class Store:
    def __init__(self, root):
        root = Path(root)
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.file = root / "browser.sqlite3"
        self.firefox_template = root / "profiles" / "default-firefox.image"
        key_path = root / "proxy.key"
        if not key_path.exists():
            # Never regenerate a lost key for an existing database.
            if self.file.exists():
                raise RuntimeError("缺少代理密钥，请从原备份恢复")
            try:
                fd = os.open(key_path, os.O_CREAT | os.O_WRONLY | os.O_EXCL, 0o600)
                with os.fdopen(fd, "wb") as dest:
                    dest.write(Fernet.generate_key())
            except FileExistsError:
                pass
        self._fernet = Fernet(key_path.read_bytes())
        self._trusted = [
            ipaddress.ip_network(n.strip(), strict=False)
            for n in os.environ.get("BROWSER_TRUSTED_PROXY_CIDRS", "").split(",") if n.strip()
        ]
        with self._db(init=True) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(SCHEMA)
            if not any(c["name"] == "protocol" for c in db.execute("PRAGMA table_info(nodes)")):
                db.execute("ALTER TABLE nodes ADD COLUMN protocol TEXT NOT NULL DEFAULT 'http'")

    @property
    def default_browser(self):
        return "firefox" if self.firefox_template.is_file() else "chrome"

    def _initialize_browser(self, profile_id):
        # Pin the operator's image per new identity. Editing, assigning an IP
        # and replaying a request must never change an existing browser.
        if self.default_browser != "firefox":
            return
        image = self.firefox_template.read_text(encoding="ascii").strip()
        require(re.fullmatch(r"sha256:[0-9a-f]{64}", image), "默认 Firefox 镜像配置异常", 503)
        marker = firefox_marker(self.firefox_template.parent, profile_id)
        marker.parent.mkdir(mode=0o700, exist_ok=True)
        with marker.open("x", encoding="ascii") as out:
            out.write(image + "\n")

    def assign_missing_uas(self):
        """One-time upgrade for existing identities. Safe to repeat without reassigning."""
        with self._db(write=True) as db:
            missing = db.execute("SELECT id,tenant FROM profiles WHERE ua='' ORDER BY created_at,id").fetchall()
            for row in missing:
                db.execute("UPDATE profiles SET ua=?,version=version+1,updated_at=? WHERE id=?",
                           (_new_ua(db), now(), row["id"]))
                self._log(db, {"id": "system", "name": "系统", "tenant": row["tenant"]},
                          "profile.ua_assign", row["id"])
            return len(missing)

    @contextmanager
    def _db(self, write=False, init=False):
        db = sqlite3.connect(self.file, timeout=8, isolation_level=None)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA foreign_keys=ON")
            if not init:
                db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def _permitted_host(self, host):
        require(host, "出口节点必须填写 IP 地址")
        addr = ipaddress.ip_address(host)
        require(not (addr.is_multicast or addr.is_unspecified or addr.is_link_local)
                and (addr.is_global or any(addr in net for net in self._trusted)),
                "仅可登记公网 IP 或已配置受信任网段内的地址")

    @staticmethod
    def _log(db, actor, action, target, detail=""):
        db.execute("INSERT INTO audit(tenant,actor_id,actor_name,action,target,detail,created_at) "
                   "VALUES(?,?,?,?,?,?,?)",
                   (actor_scope(actor), actor["id"], str(actor.get("name") or actor["id"])[:120],
                    action, target, detail, now()))

    def audit(self, actor, action, target, detail=""):
        """Only server-generated action codes, object IDs and safe result codes."""
        def code(value):
            return str(value) if re.fullmatch(r"[\w.:-]{0,96}", str(value)) else ""
        with self._db(write=True) as db:
            self._log(db, actor, code(action), code(target), code(detail))

    def dispatch(self, actor, method, path, data=None):
        tenant = actor_scope(actor)
        if data is None:
            data = {}
        require(isinstance(data, dict), "参数应为对象")
        parts = path.strip("/").split("/")
        if not 1 <= len(parts) <= 3:
            hidden()
        group, item, op = (parts + [None, None])[:3]
        if not all(re.fullmatch(r"[a-z0-9_-]{1,64}", s) for s in parts):
            hidden()
        with self._db(write=method != "GET") as db:
            if group == "audit" and not item and method == "GET":
                require(admin(actor), "仅管理员可查看审计记录", 403)
                rows = db.execute("SELECT actor_name,action,target,detail,created_at FROM audit "
                                  "WHERE tenant=? ORDER BY seq DESC LIMIT 300", (tenant,))
                return {"items": [dict(row) for row in rows]}
            routes = {"profiles": self._profiles, "nodes": self._nodes,
                      "proxies": self._proxies, "ip-requests": self._requests}
            if group not in routes:
                hidden()
            return routes[group](db, actor, method, item, op, data)

    def _nodes(self, db, actor, method, item, op, data):
        tenant = actor_scope(actor)
        if op:
            hidden()
        if not item and method == "GET":
            return {"items": [dict(r, enabled=bool(r["enabled"])) for r in db.execute(
                "SELECT id,name,country,host,port,protocol,enabled,created_at FROM nodes "
                "WHERE tenant=? ORDER BY country,name", (tenant,))]}
        require(admin(actor), "仅管理员可维护节点", 403)
        if method == "POST" and not item:
            name = string(data.get("name", ""), 80, "节点名称", required=True)
            cc = country(data.get("country"))
            host = ip(data.get("host"))
            self._permitted_host(host)
            port = integer(data.get("port"), 1, 65535, "端口")
            protocol = data.get("protocol", "http")
            require(protocol in ("http", "https"), "请选择 HTTP 或 HTTPS")
            item = uid()
            try:
                db.execute("INSERT INTO nodes(id,tenant,name,country,host,port,protocol,created_at) "
                           "VALUES(?,?,?,?,?,?,?,?)", (item, tenant, name, cc, host, port, protocol, now()))
            except sqlite3.IntegrityError:
                raise DomainError(409, "该出口地址和端口已登记") from None
            action = "node.create"
        elif method == "PATCH" and item:
            require(isinstance(data.get("enabled"), bool), "请选择启用或暂停")
            if not db.execute("UPDATE nodes SET enabled=? WHERE id=? AND tenant=?",
                              (data["enabled"], item, tenant)).rowcount:
                hidden()
            action = "node.enable" if data["enabled"] else "node.disable"
        else:
            hidden()
        self._log(db, actor, action, item)
        row = db.execute("SELECT id,name,country,host,port,protocol,enabled,created_at FROM nodes WHERE id=?",
                         (item,)).fetchone()
        return {"node": dict(row, enabled=bool(row["enabled"]))}

    @staticmethod
    def _visible_sql(actor, alias, public=False):
        sql, params = f"{alias}.tenant=?", [actor_scope(actor)]
        if not admin(actor):
            condition = f"{alias}.owner_id=?"
            if public:
                condition += f" OR {alias}.scope='public'"
            sql += f" AND ({condition})"
            params.append(actor["id"])
        return sql, params

    @staticmethod
    def _proxy(db, proxy_id, actor=None, write=False):
        row = db.execute(PROXY_QUERY + " WHERE p.id=?", (proxy_id,)).fetchone()
        if not row:
            hidden()
        if actor is not None:
            if actor_scope(actor) != row["tenant"]:
                hidden()
            if not admin(actor) and (row["scope"] == "public" and write or
                                     row["scope"] != "public" and row["owner_id"] != actor["id"]):
                hidden()
        return row

    def _proxy_dict(self, row, secret=False):
        result = dict(row)
        encrypted = result.pop("secret")
        result.pop("confirmed_ip")
        result.pop("tenant")
        for field in ("enabled", "node_enabled", "duplicate_ip"):
            result[field] = bool(result[field])
        result["available"] = bool(result["enabled"] and result["node_enabled"]
                                   and result["health"] == "ok"
                                   and result["bound_count"] < result["max_bindings"])
        if result["scope"] == "public":
            result["owner_id"] = result["owner_name"] = ""
        if secret:
            self._permitted_host(result["host"])
            try:
                result.update(json.loads(self._fernet.decrypt(encrypted)))
            except InvalidToken:
                raise DomainError(503, "代理认证信息无法解密，请核对密钥") from None
            self._protect_auth(result["host"], result["protocol"], result["username"])
        return result

    @staticmethod
    def _protect_auth(host, protocol, username):
        require(not username or protocol == "https" or ipaddress.ip_address(host).is_private,
                "公网代理认证需要 HTTPS 或受保护的内网链路")

    def proxy_config(self, actor, proxy_id):
        with self._db() as db:
            return self._proxy_dict(self._proxy(db, proxy_id, actor, write=True), secret=True)

    def set_proxy_health(self, proxy_id, exit_ip="", country="", error=""):
        with self._db(write=True) as db:
            old = self._proxy(db, proxy_id)
            observed = ip(exit_ip)
            cc = country.upper() if isinstance(country, str) and re.fullmatch("[A-Za-z]{2}", country) else ""
            confirmed = old["confirmed_ip"]
            if error or not observed:
                state = "error"
            elif not cc:
                state = "unknown"
            elif cc != old["country"]:
                state = "mismatch"
            elif confirmed and confirmed != observed:
                state = "changed"
            else:
                state, confirmed = "ok", observed
            db.execute("UPDATE proxies SET health=?,exit_ip=?,confirmed_ip=?,detected_country=?,"
                       "checked_at=? WHERE id=?", (state, observed or old["exit_ip"], confirmed,
                                                  cc, now(), proxy_id))
            if state in ("mismatch", "changed"):
                # Ask the supervisor to stop only affected instances. Do not
                # release a binding or invent a known state for a missing node.
                affected = db.execute(
                    """SELECT id FROM profiles WHERE tenant=? AND proxy_id=?
                       AND (desired='running' OR state IN ('starting','running'))""",
                    (old["tenant"], proxy_id)).fetchall()
                reason = "出口国家不符" if state == "mismatch" else "出口地址变化"
                system = {"id": "system", "name": "系统", "tenant": old["tenant"]}
                for row in affected:
                    db.execute("""UPDATE profiles SET desired='stopped',
                               state=CASE WHEN state='unknown' THEN state ELSE 'stopping' END,
                               detail=CASE WHEN state='unknown' THEN detail ELSE ? END,
                               version=version+1,updated_at=? WHERE id=?""",
                               (reason, now(), row["id"]))
                    self._log(db, system, "profile.proxy_stop", row["id"], f"{state}:{proxy_id}")
            return self._proxy_dict(self._proxy(db, proxy_id))

    def _proxies(self, db, actor, method, item, op, data):
        if op:
            hidden()
        if method == "POST" and item in ("preview", "import"):
            return self._import(db, actor, data, save=item == "import")
        if method == "GET" and not item:
            where, params = self._visible_sql(actor, "p", public=True)
            rows = db.execute(PROXY_QUERY + " WHERE " + where + " ORDER BY p.created_at", params)
            return {"items": [self._proxy_dict(r) for r in rows]}
        if method == "GET" and item:
            return {"proxy": self._proxy_dict(self._proxy(db, item, actor))}
        if method == "PATCH" and item:
            row = self._proxy(db, item, actor, write=True)
            limit, enabled = row["max_bindings"], row["enabled"]
            if "max_bindings" in data:
                require(admin(actor), "仅管理员可修改绑定上限", 403)
                limit = integer(data["max_bindings"], 1, 100000, "绑定上限")
            if "enabled" in data:
                require(isinstance(data["enabled"], bool), "启用状态不正确")
                enabled = data["enabled"]
            if "accept_ip" in data:
                require(row["health"] == "changed" and data["accept_ip"] == row["exit_ip"],
                        "出口已变化，请重新检测", 409)
                db.execute("UPDATE proxies SET confirmed_ip=exit_ip,health='ok' WHERE id=?", (item,))
            db.execute("UPDATE proxies SET max_bindings=?,enabled=? WHERE id=?", (limit, enabled, item))
            self._log(db, actor, "proxy.update", item, f"limit={limit},enabled={int(enabled)}")
            return {"proxy": self._proxy_dict(self._proxy(db, item))}
        hidden()


    def _import(self, db, actor, data, save):
        tenant = actor_scope(actor)
        scope = data.get("scope", "private")
        require(scope in ("public", "private"), "代理归属不正确")
        require(scope == "private" or admin(actor), "仅管理员可导入公共代理", 403)
        rows = data.get("rows")
        if rows is None:
            value = data.get("text", "")
            require(isinstance(value, str) and len(value) <= 2_000_000, "CSV 大小超过限制")
            try:
                rows = [r for r in csv.reader(io.StringIO(value.lstrip("\ufeff"))) if r]
            except csv.Error:
                raise DomainError(400, "CSV 无法解析") from None
            if rows and rows[0][0].strip().lower() in ("name", "名称", "出口名称"):
                rows.pop(0)
        require(isinstance(rows, list) and 1 <= len(rows) <= 5000, "请提供 1 至 5000 条代理")
        seen, result = set(), []
        counts = dict(imported=0, valid=0, duplicate=0, error=0)
        for index, raw in enumerate(rows, 1):
            entry = {"row": index}
            try:
                if isinstance(raw, list) and 4 <= len(raw) <= 6:
                    raw = dict(zip(("name", "country", "host", "port", "username", "password"), raw))
                require(isinstance(raw, dict), "每行需要名称、国家、地址、端口和可选用户名、密码")
                name = string(raw.get("name", ""), 80, "出口名称", required=True)
                cc = country(raw.get("country"))
                port = integer(raw.get("port"), 1, 65535, "端口")
                host = ip(raw.get("host"))
                self._permitted_host(host)
                node = db.execute("SELECT id,country,enabled,protocol FROM nodes WHERE tenant=? AND host=? AND port=?",
                                  (tenant, host, port)).fetchone()
                require(node and node["enabled"], "请使用已登记且启用的出口节点地址和端口")
                require(node["country"] == cc, "国家与出口节点不符")
                require(raw.get("protocol", node["protocol"]) == node["protocol"], "协议与节点不符")
                node_id = node["id"]
                username = string(raw.get("username", ""), 255, "代理用户名")
                password = raw.get("password", "")
                require(":" not in username and isinstance(password, str) and len(password) <= 1024
                        and not re.search(r"[\x00-\x1f\x7f]", password) and (username or not password),
                        "代理认证格式不正确")
                self._protect_auth(host, node["protocol"], username)
                if node_id in seen or db.execute("SELECT 1 FROM proxies WHERE node_id=?", (node_id,)).fetchone():
                    entry.update(status="duplicate", message="该端点已登记")
                elif save:
                    proxy_id = uid()
                    secret = self._fernet.encrypt(as_json({"username": username, "password": password}).encode())
                    db.execute("INSERT INTO proxies(id,tenant,node_id,name,scope,owner_id,owner_name,secret,"
                               "created_at) VALUES(?,?,?,?,?,?,?,?,?)",
                               (proxy_id, tenant, node_id, name, scope, actor["id"], actor.get("name") or "",
                                secret, now()))
                    entry.update(status="imported", message="已导入，等待检测", id=proxy_id)
                else:
                    entry.update(status="valid", message="可导入")
                seen.add(node_id)
            except DomainError as exc:
                entry.update(status="error", message=exc.message)
            counts[entry["status"]] += 1
            result.append(entry)
        if save:
            self._log(db, actor, "proxy.import", scope, as_json(counts))
        return {"items": result, "counts": counts}

    @staticmethod
    def _profile_dict(row):
        if row is None:
            hidden()
        record = dict(row)
        record.pop("tenant")
        if record["pending"]:
            record["pending"] = json.loads(record["pending"])
        return record

    def _profile(self, db, profile_id, actor=None):
        record = db.execute(PROFILE_QUERY + " WHERE f.id=?", (profile_id,)).fetchone()
        if actor and record and (actor_scope(actor) != record["tenant"]
                                 or (not admin(actor) and actor["id"] != record["owner_id"])):
            hidden()
        return self._profile_dict(record)

    def _check_binding(self, db, profile, proxy_id, cc):
        require(isinstance(proxy_id, str) and proxy_id, "请选择出口")
        row = self._proxy(db, proxy_id)
        # Even an administrator editing another employee's profile can only select
        # a public proxy or one belonging to that employee.
        origin = db.execute("SELECT tenant FROM profiles WHERE id=?", (profile["id"],)).fetchone()
        if row["tenant"] != origin["tenant"] or (row["scope"] == "private"
                                                 and row["owner_id"] != profile["owner_id"]):
            hidden()
        require(cc == row["country"], "请选择账号所属国家的出口", 409)
        require(row["enabled"] and row["node_enabled"], "出口暂停分配", 409)
        require(row["health"] == "ok" and cc == row["detected_country"],
                "请先核实代理的实际出口 IP 和国家", 409)
        if profile["proxy_id"] != proxy_id:
            require(row["bound_count"] < row["max_bindings"], "出口绑定名额已满，请改选", 409)
        self._permitted_host(row["host"])
        return row

    def _new_request(self, db, actor, profile):
        tenant = actor_scope(actor)
        # Prefer a free registered endpoint. A country with only occupied
        # endpoints may still submit an order; fulfillment must await capacity.
        node = db.execute(
            """SELECT n.id,n.name FROM nodes n
               WHERE n.tenant=? AND n.country=? AND n.enabled=1
               ORDER BY EXISTS(SELECT 1 FROM proxies p WHERE p.node_id=n.id),
                        EXISTS(SELECT 1 FROM ip_requests r WHERE r.node_id=n.id
                               AND r.status IN ('pending','approved')),
                        n.created_at,n.id LIMIT 1""", (tenant, profile["country"])).fetchone()
        require(node, "该国暂无已启用的出口服务器，暂不能申请新 IP", 409)
        req_id = uid()
        db.execute("INSERT INTO ip_requests(id,tenant,profile_id,profile_name,owner_id,owner_name,"
                   "applicant_id,country,node_id,node_name,status,created_at) "
                   "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                   (req_id, tenant, profile["id"], profile["name"], profile["owner_id"], profile["owner_name"],
                    actor["id"], profile["country"], node["id"], node["name"], "pending", now()))
        db.execute("UPDATE profiles SET request_id=? WHERE id=?", (req_id, profile["id"]))
        self._log(db, actor, "ip.request", req_id, profile["id"])
        return req_id

    def _save_profile(self, db, actor, item, data):
        create = not item
        tenant = actor_scope(actor)
        mode = data.get("ip_mode", "existing" if data.get("proxy_id") else ("draft" if create else "keep"))
        require(mode in ("existing", "draft", "keep", "new"), "IP 分配方式不正确")
        token = string(data.get("request_id", ""), 128, "请求编号", required=mode == "new")
        if token:
            digest = hashlib.sha256(as_json([item, data]).encode()).hexdigest()
            receipt = db.execute("SELECT * FROM receipts WHERE tenant=? AND actor=? AND token=?",
                                 (tenant, actor["id"], token)).fetchone()
            if receipt:
                require(receipt["digest"] == digest, "请求编号已用于其他操作", 409)
                response = {"profile": self._profile(db, receipt["profile_id"], actor)}
                if receipt["request_id"]:
                    response["request"] = self._request(db, actor, receipt["request_id"])
                return response

        if create:
            name = string(data.get("name", ""), 100, "身份名称", required=True)
            cc = country(data.get("country"))
            item = uid()
            db.execute("INSERT INTO profiles(id,tenant,owner_id,owner_name,name,country,ua,idle_minutes,"
                       "state,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                       (item, tenant, actor["id"], actor.get("name") or "", name, cc, _new_ua(db), 0,
                        "unassigned", now(), now()))
        old = self._profile(db, item, actor)
        if not create and "version" in data:
            require(old["version"] == data["version"], "身份已变更，请刷新后重试", 409)
        name = string(data.get("name", old["name"]), 100, "身份名称", required=True)
        cc = country(data.get("country", old["country"]))
        idle = integer(data.get("idle_minutes", old["idle_minutes"]), 0, 43200, "空闲分钟")
        active = old["desired"] == "running" or old["state"] not in ("unassigned", "stopped", "error")
        if old["request_status"] in ("pending", "approved"):
            require(mode == "keep" and cc == old["country"] and name == old["name"],
                    "该身份有待审批或已批准的申请，不能变更采购内容", 409)

        pending = {} if data.get("discard_pending") else old["pending"] or {}
        target = pending.get("proxy_id", old["proxy_id"])
        # An older form may echo the value it loaded or the old blank default.
        if not create and data.get("ua"):
            require(data["ua"] == old["ua"], "UA 已固定，不能更改，请刷新后重试", 409)
        if mode == "existing":
            target = data.get("proxy_id")
            require(target, "请选择已有出口")
        elif mode in ("draft", "new"):
            require(not active, "请正常停止后再解除绑定", 409)
            if mode == "new":
                require(not old["proxy_id"], "已有出口，请先显式解绑后再申请", 409)
            target = None
        if active:
            require(cc == old["country"], "请停止身份后再修改国家", 409)
        if target and (target != old["proxy_id"] or cc != old["country"]):
            self._check_binding(db, old, target, cc)
        pending = None
        state, detail = old["state"], old["detail"]
        if active:
            if target != old["proxy_id"]:
                # Older managers also read 'ua' from pending during a code rollback.
                pending = as_json({"proxy_id": target, "ua": old["ua"]})
            target = old["proxy_id"]
        elif target != old["proxy_id"] or cc != old["country"]:
            state, detail = ("stopped" if target else "unassigned"), ""
        db.execute("UPDATE profiles SET name=?,country=?,proxy_id=?,idle_minutes=?,pending=?,"
                   "state=?,detail=?,version=version+?,updated_at=? WHERE id=?",
                   (name, cc, target, idle, pending, state, detail, int(not create), now(), item))
        self._log(db, actor, "profile.create" if create else "profile.edit", item)
        new_id = self._new_request(db, actor, self._profile(db, item)) if mode == "new" else None
        if token:
            db.execute("INSERT INTO receipts VALUES(?,?,?,?,?,?)",
                       (tenant, actor["id"], token, digest, item, new_id))
        response = {"profile": self._profile(db, item)}
        if new_id:
            response["request"] = self._request(db, actor, new_id)
        if create:
            self._initialize_browser(item)
        return response

    def _profiles(self, db, actor, method, item, op, data):
        if not item and method == "GET":
            where, params = self._visible_sql(actor, "f")
            rows = db.execute(PROFILE_QUERY + " WHERE " + where + " ORDER BY f.created_at DESC", params)
            return {"items": [self._profile_dict(r) for r in rows]}
        if not op and ((not item and method == "POST") or (item and method == "PATCH")):
            return self._save_profile(db, actor, item, data)
        if not item:
            hidden()
        profile = self._profile(db, item, actor)
        if method == "GET" and not op:
            return {"profile": profile}
        if method == "PUT" and op == "proxy":
            return self._save_profile(db, actor, item, {**data, "ip_mode": "existing"})
        if method != "POST" or op not in ("start", "stop"):
            hidden()
        state = profile["state"]
        if op == "start":
            if profile["desired"] == "running" and state in ("running", "starting"):
                return {"profile": profile}
            require(state not in ("stopping", "unknown"), "请先核实原实例状态", 409)
            require(not profile["pending"], "换绑尚未完成，请先处理待生效配置", 409)
            self._check_binding(db, profile, profile["proxy_id"], profile["country"])
            desired, transition = "running", "starting"
        else:
            if profile["desired"] == "stopped" and state in ("unassigned", "stopped", "stopping"):
                return {"profile": profile}
            desired, transition = "stopped", "unknown" if state == "unknown" else "stopping"
        db.execute("UPDATE profiles SET desired=?,state=?,detail='',version=version+1,updated_at=? "
                   "WHERE id=?", (desired, transition, now(), item))
        self._log(db, actor, "profile." + op, item)
        return {"profile": self._profile(db, item)}

    @staticmethod
    def _request(db, actor, item):
        row = db.execute("SELECT * FROM ip_requests WHERE id=? AND tenant=?",
                         (item, actor_scope(actor))).fetchone()
        if not row or (not admin(actor) and row["owner_id"] != actor["id"]):
            hidden()
        result = dict(row)
        result.pop("tenant")
        return result

    def _requests(self, db, actor, method, item, op, data):
        if method == "GET" and not item:
            where, params = self._visible_sql(actor, "r")
            items = [dict(r) for r in db.execute("SELECT * FROM ip_requests r WHERE " + where +
                                                 " ORDER BY r.created_at DESC", params)]
            for row in items:
                row.pop("tenant")
            return {"items": items}
        if not item:
            hidden()
        req = self._request(db, actor, item)
        if method == "GET" and not op:
            return {"request": req}
        if method != "POST" or op not in ("decision", "cancel"):
            hidden()
        reason = string(data.get("reason", ""), 500, "审批备注")
        if op == "decision":
            require(admin(actor), "仅管理员可审批新 IP 申请", 403)
            choice = data.get("decision")
            require(choice in ("approve", "reject"), "审批结果不正确")
            status = "approved" if choice == "approve" else "rejected"
        else:
            status = "cancelled"
        if req["status"] == status:
            return {"request": req}
        require(req["status"] == "pending", "该申请已有处理结果", 409)
        # No cloud execution is enabled. 'approved' is deliberately not 'delivered'.
        db.execute("UPDATE ip_requests SET status=?,reason=?,decided_by=?,decided_at=? "
                   "WHERE id=? AND status='pending'", (status, reason, actor.get("name") or actor["id"],
                                                       now(), item))
        db.execute("UPDATE profiles SET version=version+1,updated_at=? WHERE id=?",
                   (now(), req["profile_id"]))
        self._log(db, actor, "ip." + status, item, req["profile_id"])
        return {"request": self._request(db, actor, item)}


    # Service-only methods. Browser workers receive a minimal, decrypted
    # endpoint over the private control plane, never a filesystem path or URL
    # chosen by the submitting user.
    def profiles_for_runtime(self):
        with self._db() as db:
            return [self._profile_dict(row) for row in db.execute(PROFILE_QUERY)]

    def runtime_config(self, profile_id):
        with self._db() as db:
            profile = self._profile(db, profile_id)
            proxy = self._check_binding(db, profile, profile["proxy_id"], profile["country"])
            return profile, self._proxy_dict(proxy, secret=True)

    def idle_stop(self, profile_id, version):
        """Caller serializes with gateway connect and rechecks connection count."""
        with self._db(write=True) as db:
            row = db.execute("SELECT tenant FROM profiles WHERE id=? AND idle_minutes>0 "
                             "AND desired='running' AND state='running' AND version=?",
                             (profile_id, version)).fetchone()
            if not row:
                return False
            db.execute("UPDATE profiles SET desired='stopped',state='stopping',detail='',"
                       "version=version+1,updated_at=? WHERE id=?", (now(), profile_id))
            self._log(db, {"id": "system", "name": "系统", "tenant": row["tenant"]},
                      "profile.idle_stop", profile_id)
            return True

    def set_runtime(self, profile_id, state, detail=""):
        """Record confirmed node state. Never apply edits until the old instance stops."""
        require(state in ("running", "starting", "stopping", "stopped", "error", "unknown"),
                "未知运行状态")
        with self._db(write=True) as db:
            profile = self._profile(db, profile_id)
            target, pending = profile["proxy_id"], profile["pending"]
            desired = profile["desired"]
            # Show only safe messages (never raw exception bodies, URLs or credentials).
            detail = str(detail or "")
            if not re.fullmatch(r"[\u4e00-\u9fff0-9 、，。；：！（）_-]{0,160}", detail):
                detail = "节点异常，请检查运行节点" if state in ("unknown", "error") else ""
            if state == "error":
                desired = "stopped"
            if state == "stopped" and pending:
                try:
                    self._check_binding(db, profile, pending["proxy_id"], profile["country"])
                except DomainError:
                    # Old binding persists; a fresh explicit choice or discard is required.
                    desired, detail = "stopped", "待生效的出口不可用或已满，请改选或取消修改"
                else:
                    target, pending = pending["proxy_id"], None
            if state == "stopped" and not target:
                state = "unassigned"
            if state in ("starting", "running") and desired == "stopped":
                state = "stopping"
            if (profile["state"], profile["desired"], profile["detail"], profile["pending"]) != (
                    state, desired, detail, pending):
                db.execute("UPDATE profiles SET state=?,desired=?,detail=?,proxy_id=?,pending=?,"
                           "version=version+?,updated_at=? WHERE id=?",
                           (state, desired, detail, target, as_json(pending) if pending else None,
                            int(pending != profile["pending"]), now(), profile_id))
            return self._profile(db, profile_id)
