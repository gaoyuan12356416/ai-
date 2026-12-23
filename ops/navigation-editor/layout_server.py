"""Store sidebar layout revisions independently of the application's permission catalog."""
import http.client
import json
import os
import re
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit


UI = "/api/ui/navigation-layout"
ADMIN = "/api/admin/navigation-layout"
ORIGIN = "https://ai.yingliangads.com"
DB_PATH = "/mnt/data-disk/navigation-editor/data/layout.sqlite3"
MAX_BYTES = 1024 * 1024
COMMON = {"key", "label", "hidden", "adminOnly", "module"}
GROUP_FIELDS = COMMON | {"items"}
ITEM_FIELDS = COMMON | {"description", "custom", "href"}


class Problem(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def check(ok, message):
    if not ok:
        raise Problem(400, message)


def encode(data):
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def valid_link(href):
    if not isinstance(href, str) or not href or len(href) > 4096:
        return False
    if re.search(r'[\s\x00-\x1f\x7f\\<>"]', href):
        return False
    if href.startswith("/"):
        return not href.startswith("//")
    try:
        url = urlsplit(href)
        if url.scheme not in ("http", "https") or not url.hostname or "@" in url.netloc:
            return False
        if url.port == 0 or "%" in url.netloc:
            return False
        if ":" in url.hostname:
            return bool(re.fullmatch(r"\[[0-9a-fA-F:.]+\](?::[0-9]+)?", url.netloc))
        host = url.hostname.encode("idna").decode("ascii").rstrip(".")
        return bool(host and all(re.fullmatch(r"[a-zA-Z0-9_-]+", label) for label in host.split(".")))
    except (ValueError, UnicodeError):
        return False


def validate_node(node, fields, seen):
    check(isinstance(node, dict) and node.keys() <= fields, "布局含有不支持的字段，请刷新页面后再试")
    key = node.get("key")
    check(isinstance(key, str) and re.fullmatch(r"[\w.:-]{1,128}", key), "分组或入口标识不正确")
    check(key not in seen, "存在重复的分组或入口，请检查后再保存")
    seen.add(key)
    for name in ("hidden", "adminOnly", "custom"):
        check(name not in node or type(node[name]) is bool, "显示或权限选项不正确")
    for name, size in (("label", 160), ("module", 128), ("description", 2000)):
        value = node.get(name, "")
        check(isinstance(value, str) and len(value) <= size and "\x00" not in value, "名称、说明或权限字段不正确")
    if fields is GROUP_FIELDS or node.get("custom") or "label" in node:
        check(node.get("label", "").strip(), "分组或入口名称不能为空")


def validate(payload):
    check(isinstance(payload, dict) and set(payload) == {"baseVersion", "layout"}, "请提供布局和当前版本")
    base = payload["baseVersion"]
    check(type(base) is int and base >= 0, "保存版本号不正确")
    layout = payload["layout"]
    check(isinstance(layout, dict) and set(layout) == {"groups"} and isinstance(layout["groups"], list),
          "请提供分组列表")
    groups, entries = set(), set()
    for group in layout["groups"]:
        validate_node(group, GROUP_FIELDS, groups)
        check(isinstance(group.get("items"), list), "请提供分组内的入口列表")
        for item in group["items"]:
            validate_node(item, ITEM_FIELDS, entries)
            if item.get("custom"):
                check(item["key"].startswith("custom_") and item["key"] != "custom_", "自建链接标识不正确")
                check(valid_link(item.get("href")), "请使用站内路径或不含凭据的 HTTP 或 HTTPS 链接")
            else:
                check("href" not in item, "内置入口的地址由系统维护")
    return base, encode(layout)


class LayoutStore:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self.connect()) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS revisions (
                version INTEGER PRIMARY KEY, layout TEXT NOT NULL, updated_at TEXT NOT NULL,
                actor TEXT NOT NULL, author TEXT NOT NULL)""")

    def connect(self):
        db = sqlite3.connect(self.path, timeout=5)
        db.row_factory = sqlite3.Row
        return db

    @staticmethod
    def snapshot(db, admin, version=None):
        if version is None:
            row = db.execute("SELECT * FROM revisions ORDER BY version DESC LIMIT 1").fetchone()
        else:
            row = db.execute("SELECT * FROM revisions WHERE version=?", (version,)).fetchone()
            if version and not row:
                raise Problem(404, "找不到该历史版本")
        result = ({"version": row["version"], "updatedAt": row["updated_at"], "layout": json.loads(row["layout"])}
                  if row else {"version": 0, "updatedAt": None, "layout": None})
        if admin:
            result["history"] = [dict(r) for r in db.execute(
                "SELECT version, updated_at AS updatedAt, author FROM revisions ORDER BY version DESC LIMIT 20")]
        return result

    def read(self, admin=False, version=None):
        with closing(self.connect()) as db:
            db.execute("BEGIN")
            return self.snapshot(db, admin, version)

    def save(self, payload, user):
        base, layout = validate(payload)
        actor = encode([user.get("tenant_key"), user["user_id"]])
        author = user.get("name") or "管理员"
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            last = db.execute("SELECT * FROM revisions ORDER BY version DESC LIMIT 1").fetchone()
            version = last["version"] if last else 0
            same = last and last["layout"] == layout
            # A retry after a lost response may acknowledge the same author's exact last write.
            if base != version and not (same and base == version - 1 and actor == last["actor"]):
                raise Problem(409, "导航已被其他操作更新，请先获取最新版本")
            if not same:
                now = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
                db.execute("INSERT INTO revisions(version,layout,updated_at,actor,author) VALUES(?,?,?,?,?)",
                           (version + 1, layout, now, actor, author))
            return self.snapshot(db, True)


def authenticate(cookie, admin):
    if not cookie:
        raise Problem(401, "请先登录后台")
    try:
        with closing(http.client.HTTPConnection("127.0.0.1", 8787, timeout=4)) as conn:
            conn.request("GET", "/api/ui/topbar", headers={"Cookie": cookie})
            response = conn.getresponse()
            if response.status in (401, 403):
                raise Problem(response.status, "请重新登录并检查权限")
            if response.status != 200:
                raise Problem(503, "暂时无法核实登录状态")
            auth = json.loads(response.read())
    except (OSError, http.client.HTTPException, ValueError):
        raise Problem(503, "暂时无法核实登录状态") from None
    user = auth.get("user") if isinstance(auth, dict) else None
    if not isinstance(user, dict) or not user.get("user_id") or auth.get("authenticated") is not True:
        raise Problem(401, "请先登录后台")
    if admin and user.get("is_admin") is not True:
        raise Problem(403, "仅管理员可编辑导航")
    return user


def same_origin(headers):
    if "Origin" in headers:
        return headers["Origin"] == ORIGIN
    return headers.get("Referer", "").startswith(ORIGIN + "/")


def visible_layout(result, user):
    """Do not drop built-in placements, including hidden items or restricted groups."""
    if user.get("is_admin") is True or result["layout"] is None:
        return result
    permissions = user.get("permissions") or {}

    def permitted(node):
        return (not node.get("adminOnly") and not node.get("hidden")
                and (not node.get("module") or permissions.get(node["module"]) is True))

    for group in result["layout"]["groups"]:
        group["items"] = [item for item in group["items"]
                          if not item.get("custom") or (permitted(group) and permitted(item))]
    return result


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass  # Do not log request paths, credentials or upstream responses.

    def handle_request(self, write):
        url = urlsplit(self.path)
        if url.path not in (UI, ADMIN) or (write and url.path != ADMIN):
            raise Problem(404, "未找到该页面")
        admin = url.path == ADMIN
        if write:
            if not same_origin(self.headers):
                raise Problem(403, "请从后台页面保存导航")
            if self.headers.get_content_type() != "application/json":
                raise Problem(415, "请使用 JSON 格式提交")
        user = authenticate(self.headers.get("Cookie"), admin)
        if write:
            check(not url.query, "保存请求不支持查询参数")
            length = int(self.headers.get("Content-Length", "0"))
            if length > MAX_BYTES:
                raise Problem(413, "导航配置过大，请缩短链接或说明")
            check(length > 0, "保存内容不能为空")
            data = self.rfile.read(length)
            check(len(data) == length, "保存内容不完整")
            return self.server.store.save(json.loads(data.decode("utf-8")), user)
        version = None
        if url.query:
            params = parse_qs(url.query, keep_blank_values=True, max_num_fields=4)
            check(admin and set(params) == {"version"} and len(params["version"]) == 1,
                  "仅管理员可按版本读取导航")
            value = params["version"][0]
            check(re.fullmatch(r"[0-9]{1,18}", value), "版本号不正确")
            version = int(value)
        return visible_layout(self.server.store.read(admin, version), user)

    def respond(self, write):
        try:
            result = self.handle_request(write)
            status = 200
        except Problem as issue:
            status, result = issue.status, {"error": str(issue)}
        except (ValueError, RecursionError):
            status, result = 400, {"error": "导航配置格式不正确"}
        except (sqlite3.Error, OSError):
            status, result = 503, {"error": "导航存储暂不可用，请稍后重试"}
        data = encode(result).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "private, no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self.respond(False)

    def do_POST(self):
        self.respond(True)


if __name__ == "__main__":
    os.umask(0o077)
    with ThreadingHTTPServer(("127.0.0.1", 19087), Handler) as server:
        server.store = LayoutStore(os.environ.get("NAV_DB", DB_PATH))
        server.serve_forever()
