"""Read-only Zhangyue catalog. Keep the original VividDrama routes and permission."""
import hashlib
import json
import logging
import re
import threading
import time
from concurrent.futures import Future
from urllib.parse import parse_qs, urlsplit

MODULE = "vividdrama_library"
KEY = "vividDramaLibrary"
LABEL = "掌阅短剧库"
TABLE = "`kunlunads_dev`.`ads_drama_resource`"
SCOPE = "app_id IN (3620,3628) AND sub_number>0 AND content_id<>'' AND sub_url<>''"
FIELDS = """'id',id,'app_id',app_id,'cid',content_id,'name',name,'series',series_code,
            'language',language,'country',country,'audio',audio_type,
            'number',sub_number,'filename',file_name,'version',SHA2(sub_url,256)"""
CATALOG_SQL = f"""SELECT HEX(JSON_OBJECT({FIELDS}, 'cover',cover,'description',`desc`,
     'created',DATE_FORMAT(created_at,'%Y-%m-%d %H:%i:%s'),
     'updated',DATE_FORMAT(updated_at,'%Y-%m-%d %H:%i:%s')))
     FROM {TABLE} WHERE {SCOPE} ORDER BY updated_at DESC,id"""
LOG = logging.getLogger(__name__)


def ensure_navigation(groups):
    """The caller supplies a freshly loaded, normalized navigation tree."""
    existing = next((item for g in groups for item in g.get("items", []) if item.get("key") == KEY), None)
    if existing is not None:
        if existing.get("label") == "VividDrama 短剧库":
            existing["label"] = LABEL
        return groups
    target = next((g for g in groups if g.get("key") == "partner_libraries"), None)
    if target is None:
        target = dict(key="partner_libraries", label="合作方剧库", order=16, enabled=True)
        groups.append(target)
    target.setdefault("items", []).append(dict(
        key=KEY, label=LABEL, order=40, href="/vividdrama-library.html",
        module=MODULE, enabled=True))
    return groups


def media_url(value):
    try:
        u = urlsplit(value or "")
        if u.scheme == "https" and u.hostname and not u.username and not u.password:
            return value
    except ValueError:
        pass
    return ""


def rows(query, statement):
    # Hex framing preserves literal tabs, newlines and backslashes in file names.
    for row in query(statement, timeout_seconds=8, via_stdin=True):
        yield json.loads(bytes.fromhex(row[0]).decode("utf-8"))


def variant(r):
    return (r["app_id"], r["cid"], r["language"] or "", r["country"] or "", r["audio"])


def build_catalog(records):
    groups, seen = {}, set()
    for r in records:
        identity = variant(r)
        # Repeated platform rows may refer to exactly the same episode and file.
        source = (identity, r["number"], r["version"], r["filename"])
        if source in seen:
            continue
        seen.add(source)
        if identity not in groups:
            key = hashlib.sha256(json.dumps(identity).encode()).hexdigest()[:24]
            groups[identity] = dict(key=key, app_id=r["app_id"], cid=r["cid"], name=r["name"].strip() or r["cid"],
                language=r["language"], country=r["country"], audio=r["audio"],
                series=r["series"], description=(r["description"] or "").strip(),
                cover=media_url(r["cover"]), created=r["created"], updated=r["updated"], episodes=[])
        drama = groups[identity]
        drama["created"] = min(drama["created"], r["created"])
        drama["updated"] = max(drama["updated"], r["updated"])
        drama["episodes"].append({field: r[field] for field in ("id", "number", "filename", "version")})
    for drama in groups.values():
        drama["episodes"].sort(key=lambda ep: ep["number"])
        drama["count"] = len({ep["number"] for ep in drama["episodes"]})
    return {"items": list(groups.values()), "as_of": int(time.time())}


class Catalog:
    def __init__(self):
        self.lock = threading.Lock()
        self.payload = self.inflight = None
        self.expiry = 0

    def read(self, query, refresh=False):
        with self.lock:
            if not refresh and self.payload is not None and time.monotonic() < self.expiry:
                return self.payload
            future = self.inflight
            owner = future is None
            if owner:
                future = self.inflight = Future()
        if not owner:
            return future.result(timeout=18)
        try:
            payload = build_catalog(rows(query, CATALOG_SQL))
            with self.lock:
                self.payload = payload
                self.expiry = time.monotonic() + 30
            future.set_result(payload)
            return payload
        except Exception as exc:
            future.set_exception(exc)
            raise
        finally:
            with self.lock:
                self.inflight = None


CATALOG = Catalog()


def sources(query, ids):
    if not 1 <= len(ids) <= 64 or not all(re.fullmatch("[0-9a-fA-F]{32}", v) for v in ids):
        raise ValueError("invalid ids")
    values = ",".join("'" + v + "'" for v in dict.fromkeys(ids))
    statement = f"""SELECT HEX(JSON_OBJECT({FIELDS},'url',sub_url)) FROM {TABLE}
                    WHERE {SCOPE} AND id IN ({values})"""
    return {"items": [{**r, "url": media_url(r["url"])} for r in rows(query, statement)
                      if r["id"] in ids and media_url(r["url"])]}


def dispatch(handler, parsed, app):
    def reply(status, data):
        app["json_response"](handler, status, data, no_store=True)

    session = app["load_session"](handler._cookies().get(app["SESSION_COOKIE_NAME"], ""))
    if not session or session.get("auth_type") == "api_token" or not all(
            session.get(k) for k in ("tenant_key", "user_id")):
        return reply(401, {"error": "cookie_auth_required", "message": "请先使用飞书登录"})
    try:
        if not app["has_module_permission"](session, MODULE) or not app["navigation_item_access"](
                session, KEY, app["load_navigation_config"]()).get("allowed"):
            return reply(403, {"error": "permission_denied", "message": f"请联系管理员开通{LABEL}权限"})
        if str(app["MYSQL_PORT"]) != "63350":
            return reply(503, {"message": "剧库只读数据源配置不可用"})
        # This existing bounded runner uses the host's FIFO-gated mysql client.
        query = app["ad_control_run_mysql"]
        params = parse_qs(parsed.query, keep_blank_values=True)
        if parsed.path == "/api/vividdrama/catalog" and not (set(params) - {"refresh"}):
            data = CATALOG.read(query, params.get("refresh") == ["1"])
        elif parsed.path == "/api/vividdrama/sources" and set(params) == {"ids"}:
            ids = params["ids"][0].split(",")
            if len(params["ids"]) != 1 or len(ids) > 64 or not all(re.fullmatch("[0-9a-fA-F]{32}", v) for v in ids):
                return reply(400, {"message": "资源编号无效"})
            data = sources(query, ids)
        else:
            return reply(400, {"message": "剧库请求参数无效"})
    except Exception as exc:
        LOG.warning("Zhangyue catalog read failed: %s", type(exc).__name__)
        return reply(503, {"error": "catalog_unavailable", "message": "剧库读取失败，请稍后重试"})
    return reply(200, data)
