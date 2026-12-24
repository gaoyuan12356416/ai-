"""NetShort CPS v4.5. Only reads may refresh a token and replay the request."""
import json
import math
import re
import threading
import time
from datetime import date
from decimal import Decimal
from urllib.parse import urlsplit

import requests


_ROOT = "/cps/open/v1"
_TOKEN = "/oauth2/token"
_CREATE = "/monitorLink/create"
_CATALOG = "/shortPlay/list"
_ORDERS = "/order/list"
_SUMMARY = "/order/adSummary"
_DETAIL = "/order/adDetail"
_MESSAGES = {
    400: "参数、日期跨度或分页不合法", 401: "应用凭证无效或令牌已失效",
    403: "IP 或渠道未授权", 429: "接口限流，请稍后再试",
    500: "供应商服务内部错误", 503: "供应商依赖服务暂不可用",
    210002: "分销商未通过认证", 210401: "渠道未开通该产品",
    210402: "渠道未授权给分销商", 210403: "仅社媒和 DSP 渠道支持建链",
    210405: "渠道推广或回传配置不完整", 210406: "备注请使用 customExt",
    240001: "应用未开通接口权限", 240002: "敏感接口未配置 IP 白名单",
    240003: "渠道未授权给当前应用",
}
_FIELDS = {
    _CATALOG: "shortPlayId businessId shortPlayName shortPlayLibraryRemark language "
              "shortPlayCover shotIntroduce totalEpisode tags publishTime updateTime rank "
              "banner_img free_chapter_count disk_path name_cn publiced_at auth_time",
    "/shortPlay/info": "shortPlayId language shortPlayCover shotIntroduce shortPlayName "
                       "nameCn totalEpisode publishTime updateTime supportLanguages tags chapterList",
    "/shortPlay/playUrl": "order url video_id",
    "/material/list": "shortPlayId materialUrl materialType",
    _CREATE: "linkId linkUrl shortLinkUrl expandLinkUrl",
    _ORDERS: "orderId theaterId chapterId orderAmount currencyType amount afterFeeAmount "
             "createTime refundTime promotionCode linkId language orderStatus campaign clickId",
    _SUMMARY: "date ad_revenue_dollars",
    _DETAIL: "date linkId campaign ad_revenue_dollars",
    "chapterList": "chapterNumber chapterCover",
    "disk_path": "order url video_id",
}
_MONEY = {"orderAmount", "amount", "afterFeeAmount", "ad_revenue_dollars"}
_URLS = {"url", "shortPlayCover", "banner_img", "chapterCover", "materialUrl",
         "linkUrl", "shortLinkUrl", "expandLinkUrl"}


class ProviderError(RuntimeError):
    """Never expose raw upstream error text, request URLs, headers or tokens."""

    def __init__(self, message, *, code="invalid_response", trace_id="", retry_after=None, unknown=False):
        super().__init__(message)
        self.code = code
        self.trace_id = trace_id
        self.retry_after = retry_after
        self.unknown = unknown


def _web_url(value, secure=False):
    try:
        u = urlsplit(value)
        return (u.scheme in (("https",) if secure else ("https", "http")) and bool(u.hostname)
                and u.username is None and u.password is None and not re.search(r"[\s\\\x00-\x1f]", value))
    except (TypeError, ValueError, AttributeError):
        return False


def normalize_link(payload):
    if not isinstance(payload, dict):
        raise ProviderError("建链参数格式有误", code=400)
    if payload.get("campaignExt"):
        raise ProviderError(_MESSAGES[210406], code=210406)
    kind = str(payload.get("linkType", 1))
    channel = payload.get("channelNo")
    if kind not in ("1", "2") or not isinstance(channel, str) or not channel.strip():
        raise ProviderError("请填写渠道号并选择链接类型", code=400)
    result = {"channelNo": channel.strip(), "linkType": int(kind)}
    if kind == "1":
        result["shortPlayId"] = _story(payload.get("shortPlayId"))
    for field in ("subChannel", "subId", "customExt"):
        v = payload.get(field)
        if v in (None, ""):
            continue
        if not isinstance(v, str) or len(v) > 128 or re.search(r"[\s&?#\x00-\x1f]", v):
            raise ProviderError(field + " 最长 128 字符，不能含空白及 & ? #", code=400)
        result[field] = v
    return result


def _story(value):
    if type(value) not in (int, str) or not str(value).strip():
        raise ProviderError("请指定短剧 ID", code=400)
    return str(value).strip()


def _day(value):
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise ValueError
    return date.fromisoformat(value)


def _interval(start, end, max_days):
    try:
        if 0 <= (_day(end) - _day(start)).days < max_days:
            return {"startDate": start, "endDate": end}
    except ValueError:
        pass
    raise ProviderError(f"请按 yyyy-MM-dd 选择最多 {max_days} 个自然日", code=400)


def _project(path, row, trace):
    """Keep only documented business keys. IDs and decimal amounts must never round in JS."""
    def invalid():
        return ProviderError("NetShort 返回的业务字段格式异常", trace_id=trace, unknown=path == _CREATE)

    if not isinstance(row, dict):
        raise invalid()
    out = {}
    for k in _FIELDS[path].split():
        if k not in row:
            continue
        v = row[k]
        if v is None:
            out[k] = None
        elif k in ("chapterList", "disk_path"):
            if not isinstance(v, list):
                raise invalid()
            out[k] = [_project(k, i, trace) for i in v]
        elif k in ("tags", "supportLanguages"):
            if not isinstance(v, list):
                raise invalid()
            out[k] = [x for x in v if isinstance(x, str)]
        elif k in _URLS:
            out[k] = v if isinstance(v, str) and _web_url(v) else None
        elif k.endswith("Id") or k == "video_id" or k in _MONEY:
            if type(v) not in (str, int, Decimal) or (isinstance(v, Decimal) and not v.is_finite()):
                raise invalid()
            out[k] = str(v) if str(v).strip() else None
        elif type(v) in (int, str):
            out[k] = v
        else:
            raise invalid()
    return out


def normalize_receipt(result, trace=""):
    """Use the same field and URL rules for a direct response or a verified receipt."""
    record = _project(_CREATE, result, trace)
    if not record.get("linkId") or not record.get("linkUrl"):
        raise ProviderError("建链回执不完整，请核对供应商记录", trace_id=trace, unknown=True)
    if trace:
        record["traceId"] = trace
    return record


class Provider:
    def __init__(self, base_url, client_id, client_secret, *, http=None, interval=0.25):
        origin = (base_url or "").rstrip("/")
        self._base = origin if origin.endswith(_ROOT) else origin + _ROOT
        self._id, self._secret = client_id, client_secret
        self._http = http or requests
        self._interval = interval
        self._token, self._expires = "", 0
        self._auth_lock, self._pace_lock = threading.Lock(), threading.Lock()
        self._next, self._blocked = {}, {}

    def _pace(self, path):
        # Re-check Retry-After on waking; an earlier request may have hit 429.
        while True:
            with self._pace_lock:
                now = time.monotonic()
                wait = self._blocked.get(path, 0) - now
                if wait > 0:
                    raise ProviderError(_MESSAGES[429], code=429, retry_after=math.ceil(wait))
                delay = self._next.get(path, 0) - now
                if delay <= 0:
                    self._next[path] = now + self._interval
                    return
            time.sleep(delay)

    def _send(self, path, payload, token=None):
        self._pace(path)
        write = path == _CREATE
        method = "GET" if path.startswith("/shortPlay/") else "POST"
        options = {"params" if method == "GET" else "json": payload}
        if path == _TOKEN:
            options = {"data": payload}
        else:
            options["headers"] = {"Authorization": "Bearer " + token}
        try:
            response = self._http.request(method, self._base + path, allow_redirects=False,
                                          timeout=(8, 45), **options)
        except (requests.RequestException, OSError, ValueError):
            raise ProviderError("NetShort 网络请求失败", code="network", unknown=write) from None

        # Parse from bytes with Decimal even when requests uses simplejson.
        try:
            body = json.loads(response.content, parse_float=Decimal)
        except (ValueError, TypeError):
            body = None
        body = body if isinstance(body, dict) else {}
        trace = body.get("traceId")
        if (not isinstance(trace, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", trace)
                or any(v and v in trace for v in (self._id, self._secret, token))):
            trace = ""
        status = response.status_code
        code = body.get("code") if status == 200 else status
        if not re.fullmatch(r"[0-9]{3,6}", str(code)):
            raise ProviderError("NetShort 返回格式异常", trace_id=trace, unknown=write)
        code = int(code)
        if code == 429:
            retry = str(response.headers.get("Retry-After", ""))
            seconds = int(retry) if re.fullmatch(r"[0-9]{1,9}", retry) else 1
            with self._pace_lock:
                self._blocked[path] = max(self._blocked.get(path, 0), time.monotonic() + seconds)
            raise ProviderError(_MESSAGES[429], code=code, trace_id=trace, retry_after=seconds)
        if code != 200:
            # Only an explicit rejection allows the caller to abandon a create attempt.
            rejected = code in _MESSAGES and code not in (500, 503)
            raise ProviderError(_MESSAGES.get(code, "NetShort 接口返回错误"), code=code,
                                trace_id=trace, unknown=write and not rejected)
        return body.get("data"), trace

    def _access_token(self):
        with self._auth_lock:
            started = time.monotonic()
            if self._token and started < self._expires:
                return self._token
            if (not self._id or not self._secret or not _web_url(self._base, secure=True)
                    or urlsplit(self._base).path != _ROOT or "?" in self._base or "#" in self._base):
                raise ProviderError("NetShort 需要配置 HTTPS 接口域名和应用凭据", code="missing_config")
            data, trace = self._send(_TOKEN, {"grant_type": "client_credentials",
                                            "client_id": self._id, "client_secret": self._secret})
            token = data.get("accessToken") if isinstance(data, dict) else None
            ttl = str(data.get("expiresIn")) if isinstance(data, dict) else ""
            if (not isinstance(token, str) or not re.fullmatch(r"[!-~]+", token)
                    or not re.fullmatch(r"[0-9]{1,10}", ttl) or int(ttl) <= 0):
                raise ProviderError("NetShort 换票响应异常", trace_id=trace)
            self._expires = started + int(ttl) - min(60, int(ttl) * .1)
            self._token = token
            return token

    def _call(self, path, payload):
        for attempt in (0, 1):
            token = self._access_token()
            try:
                return self._send(path, payload, token)
            except ProviderError as exc:
                if exc.code != 401:
                    raise
                with self._auth_lock:
                    if self._token == token:
                        self._token = ""
                if path == _CREATE or attempt:
                    raise

    def _pages(self, path, params):
        seen = set()
        # Page is a display counter. Only the API's cursor positions the next page.
        for page in range(1, 10001):
            payload = dict(params, page=page, pageSize=100 if path == _CATALOG else 1000)
            data, trace = self._call(path, payload)
            rows = data.get("list") if isinstance(data, dict) else None
            if (not isinstance(rows, list) or type(data.get("hasMore")) is not bool
                    or (page > 1 and not rows)):
                raise ProviderError("NetShort 分页响应异常，数据不完整", trace_id=trace)
            if data["hasMore"]:
                cursor = data.get("lastId")
                try:
                    if not rows or type(cursor) not in (int, str) or str(cursor) in seen:
                        raise ValueError
                    if path in (_SUMMARY, _DETAIL):
                        if not _day(params["startDate"]) <= _day(cursor) <= _day(params["endDate"]):
                            raise ValueError
                    elif not re.fullmatch(r"[0-9]{1,19}", str(cursor)) or int(cursor) > 2**63 - 1:
                        raise ValueError
                except ValueError:
                    raise ProviderError("NetShort 分页游标缺失、越界或未推进，数据不完整", trace_id=trace) from None
                seen.add(str(cursor))
                params["lastId"] = int(cursor) if path == _ORDERS else str(cursor)
            for row in rows:
                yield _project(path, row, trace)
            if not data["hasMore"]:
                return
        raise ProviderError("NetShort 分页过多，数据不完整", code="page_limit")

    def catalog(self, status=1, language="all"):
        if str(status) not in ("0", "1"):
            raise ProviderError("请指定上架或下架状态", code=400)
        return self._pages(_CATALOG, {"status": int(status), "language": language})

    def info(self, story_id):
        path = "/shortPlay/info"
        story = _story(story_id)
        data, trace = self._call(path, {"shortPlayId": story})
        info = _project(path, data, trace)
        if info.get("shortPlayId") != story:
            raise ProviderError("NetShort 详情与请求剧目不符", trace_id=trace)
        return info

    def episodes(self, story_id):
        path = "/shortPlay/playUrl"
        rows, trace = self._call(path, {"shortPlayId": _story(story_id)})
        if not isinstance(rows, list):
            raise ProviderError("NetShort 分集列表格式异常", trace_id=trace)
        return [_project(path, row, trace) for row in rows]

    def materials(self, story_id, language="all"):
        path = "/material/list"
        story = _story(story_id)
        data, trace = self._call(path, {"shortPlayId": story, "language": language})
        rows = data.get("list") if isinstance(data, dict) else None
        if not isinstance(rows, list):
            raise ProviderError("NetShort 投放素材列表格式异常", trace_id=trace)
        result = [_project(path, row, trace) for row in rows]
        if any(r.get("shortPlayId") != story for r in result):
            raise ProviderError("NetShort 素材与请求剧目不符", trace_id=trace)
        return result

    def create_link(self, payload):
        data, trace = self._call(_CREATE, normalize_link(payload))
        return normalize_receipt(data, trace)

    def orders(self, start, end):
        return self._pages(_ORDERS, _interval(start, end, 31))

    def ad_summary(self, start, end):
        return self._pages(_SUMMARY, _interval(start, end, 30))

    def ad_detail(self, start, end, campaign=False):
        if type(campaign) is not bool:
            raise ProviderError("campaign 分组参数无效", code=400)
        return self._pages(_DETAIL, dict(_interval(start, end, 30), campaign=campaign))
