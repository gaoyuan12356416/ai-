"""Private local snapshots and task-scoped promotion requests."""
import hashlib
import json
import os
import re
import threading
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit

from .provider import Provider, ProviderError, normalize_link
from .store import Store
from .assets import Materials
from .insights import aggregate
from . import toplists

REPORTS = ("orders", "summary", "detail", "campaign")
SYNC = ("catalog", *REPORTS)


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


class Problem(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def require(ok, message="请求参数有误", status=400):
    if not ok:
        raise Problem(status, message)


def check_dates(start, end, max_days=None):
    days = []
    for value in (start, end):
        if value or max_days:
            try:
                day = date.fromisoformat(value)
                require(day.isoformat() == value)
                days.append(day)
            except (ValueError, TypeError):
                raise Problem(400, "日期格式应为 yyyy-MM-dd") from None
    if len(days) == 2:
        length = (days[1] - days[0]).days + 1
        require(length > 0, "日期范围无效")
        if max_days:
            require(length <= max_days, "单次同步最多 %d 天" % max_days)


def permissions(user):
    admin = user.get("is_admin") is True
    grants = user.get("permissions") or {}
    library = admin or grants.get("netshort_library") is True
    report = admin or grants.get("netshort_report") is True
    require(library or report, "尚未开通 NetShort 访问权限", 403)
    return dict(canLibrary=library, canLink=library, canReport=report,
                allReports=admin, canManage=admin)


def identity(user):
    # Never derive a publisher from request-body, subId, remark or a display name.
    require(user.get("tenant_key") and user.get("user_id"), "登录身份不完整", 403)
    return json.dumps([str(user["tenant_key"]), str(user["user_id"])], separators=(",", ":"))


class Service:
    def __init__(self, root, env, provider=None):
        url = env.get("NETSHORT_BASE_URL", "").strip().rstrip("/")
        app = env.get("NETSHORT_CLIENT_ID", "").strip()
        secret = env.get("NETSHORT_CLIENT_SECRET", "")
        try:
            host = urlsplit(url)
            ok = (host.scheme == "https" and host.hostname and not host.username and not host.password
                  and not host.fragment and not host.query and host.path in ("", "/cps/open/v1"))
        except ValueError:
            ok = False
        self.configured = bool(ok and app and secret)
        self.environment = ("unconfigured" if not self.configured else
                            "test" if host.hostname == "open-test.netshortpay.com" else "production")
        self.channels = list(dict.fromkeys(c.strip() for c in env.get("NETSHORT_CHANNELS", "").split(",")
                                           if c.strip())) if self.configured else []
        self.provider = provider or Provider(url, app, secret)
        self.chart_proxy = env.get("NETSHORT_TOPLIST_PROXY", "").strip()
        # Credential rotation keeps the ledger. A new app or a test environment never shares it.
        bucket = hashlib.sha256(json.dumps([host.netloc.lower(), app]).encode()).hexdigest()[:24] if self.configured else "unconfigured"
        self.root = Path(root) / bucket
        self.store = Store(self.root / "library.sqlite3")
        self.store.mark_interrupted()
        self.lock = threading.Lock()
        self.status_path = self.root / "last-sync.json"
        self.jobs = json.loads(self.status_path.read_text("utf-8")) if self.status_path.exists() else {}
        for job in self.jobs.values():
            if job.get("state") == "running":
                job.update(state="failed", error="同步中断，请重新同步", finishedAt=now())
        self.stop = threading.Event()
        self.assets = Materials()

    def _record(self, kind, job):
        # Called with lock held. Only synchronization metadata goes here.
        self.jobs[kind] = job
        tmp = self.status_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.jobs, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, self.status_path)

    def _ready(self):
        require(self.configured, "NetShort 尚未配置接口域名或应用凭据，未请求上游", 503)

    def status(self, access):
        with self.lock:
            jobs = {k: dict(v) for k, v in self.jobs.items() if
                    (access["canLibrary"] if k == "catalog" else
                     access["allReports"] if k == "summary" else access["canReport"])}
        if not access["canManage"]:
            for job in jobs.values():
                for key in ("count", "traceId"):
                    job.pop(key, None)
        return dict(access, configured=self.configured, environment=self.environment,
                    channels=self.channels if access["canLink"] else [], sync=jobs,
                    catalog=self.store.catalog_stats() if access["canLibrary"] else {})

    def sync(self, kind, start="", end=""):
        self._ready()
        require(kind in SYNC, "请选择同步类型")
        if kind == "catalog":
            start = end = ""
        else:
            check_dates(start, end, 31 if kind == "orders" else 30)
        with self.lock:
            prev = self.jobs.get(kind, {})
            require(prev.get("state") != "running", "该数据正在同步，请稍后查看结果", 409)
            job = dict(state="running", startedAt=now(), start=start, end=end,
                       lastSuccessAt=prev.get("lastSuccessAt", ""))
            self._record(kind, job)
        worker = threading.Thread(target=self._run_sync, args=(kind, job), name="sync-" + kind,
                                  daemon=True)
        worker.start()
        return {"accepted": True}

    def _run_sync(self, kind, job):
        start, end = job["start"], job["end"]
        result = dict(job)
        try:
            if kind == "catalog":
                # Volatile free-episode URLs must be fetched on demand via playUrl only.
                def catalog():
                    for status in (1, 0):
                        for data in self.provider.catalog(status, "all"):
                            row = dict(data, status=status)
                            row.pop("disk_path", None)
                            yield row
                count = self.store.replace_catalog(catalog())
            else:
                if kind == "orders":
                    rows = self.provider.orders(start, end)
                elif kind == "summary":
                    rows = self.provider.ad_summary(start, end)
                else:
                    rows = self.provider.ad_detail(start, end, campaign=kind == "campaign")
                count = self.store.replace_report(kind, start, end, rows)
            result.update(state="succeeded", count=count, lastSuccessAt=now(), error="")
        except ProviderError as exc:
            result.update(state="failed", error=str(exc), code=exc.code, traceId=exc.trace_id,
                          retryAfter=exc.retry_after)
        except (TypeError, ValueError):
            result.update(state="failed", error="上游数据格式异常，请核对记录，未覆盖原数据")
        except Exception as exc:
            print("NetShort sync failed", kind, type(exc).__name__, flush=True)
            result.update(state="failed", error="本次同步异常，请检查存储与服务状态")
        with self.lock:
            self._record(kind, dict(result, finishedAt=now()))

    def scheduled(self):
        # Hourly overlap catches tax backfill; the first refresh each UTC day covers 30 days.
        # Each source commits independently, including adDetail without and with campaign.
        while self.configured and not self.stop.is_set():
            today = datetime.now(timezone.utc).date()
            for kind in SYNC:
                if self.stop.is_set():
                    return
                with self.lock:
                    previous = dict(self.jobs.get(kind, {}))
                last = previous.get("lastSuccessAt", "")
                end = today.isoformat()
                days = 3 if last[:10] == end else 30
                start = (today - timedelta(days=days-1)).isoformat()
                try:
                    self.sync(kind, start, end)
                except Problem as exc:
                    if exc.status != 409:
                        print("NetShort scheduler", kind, exc.status, flush=True)
                self.stop.wait(1)
            wake = time.monotonic() + 3595
            try:
                toplists.refresh_due(self.store, self.stop, proxy=self.chart_proxy)
            except Exception as exc:
                print("NetShort toplist storage failed", type(exc).__name__, flush=True)
            self.stop.wait(max(0, wake - time.monotonic()))

    def _create(self, owner, body, actor):
        req = body.get("requestId")
        require(isinstance(req, str) and re.fullmatch(r"[a-zA-Z0-9:_-]{1,128}", req),
                "请提供有效的建链请求标识")
        payload = normalize_link(body)
        existing = self.store.get_link(owner, req)
        if not existing:
            self._ready()
            require(payload["channelNo"] in self.channels, "该渠道尚未配置", 403)
            if payload["linkType"] == 1:
                row = self.store.get_story(payload["shortPlayId"])
                require(row and row["status"] == 1, "请先同步并选择已上架短剧", 409)
        try:
            fresh, receipt = self.store.begin_link(owner, req, payload, actor=actor, reuse=True)
        except ValueError:
            raise Problem(409, "该请求已提交，不能更改原参数") from None
        if not fresh:
            return receipt
        try:
            result = self.provider.create_link(payload)
        except ProviderError as exc:
            state = "unknown" if exc.unknown else "rejected"
            return self.store.finish_link(owner, req, state, error=str(exc), trace_id=exc.trace_id)
        except Exception:
            return self.store.finish_link(owner, req, "unknown", error="未取得建链回执，请核对原请求")
        return self.store.finish_link(owner, req, "succeeded", result, trace_id=result.get("traceId", ""))

    def handle(self, user, route, query, body=None):
        access = permissions(user)
        owner = identity(user)
        actor = str(user.get("name") or user.get("display_name") or "").strip()[:96]
        if body is not None:
            if route == "sync":
                require(access["canManage"], "仅管理员可同步全局数据", 403)
                return self.sync(body.get("kind"), body.get("start", ""), body.get("end", ""))
            if route == "links":
                require(access["canLink"], "未开通建链权限", 403)
                return self._create(owner, body, actor)
            raise Problem(404, "未找到接口")
        if route == "status":
            return self.status(access)
        if route in (*REPORTS, "effects"):
            require(access["canReport"] and (route != "summary" or access["allReports"]),
                    "无权查看该报表", 403)
        elif route in ("info", "episodes", "materials", "catalog", "link", "links", "download"):
            require(access["canLibrary"], "未开通剧库权限", 403)
        else:
            raise Problem(404, "未找到接口")
        if route == "download":
            self._ready()
            return self.assets.open(owner, query.get("key", ""), self.store)
        if route in ("info", "episodes", "materials"):
            self._ready()
            story = query.get("shortPlayId")
            require(story, "缺少短剧 ID")
            row = self.store.get_story(story)
            require(row, "请先同步剧库", 404)
            if route == "info":
                return self.provider.info(story)
            require(row["status"] == 1, "该剧已下架", 409)
            if route == "episodes":
                return {"list": self.provider.episodes(story)}
            items = self.provider.materials(story, query.get("language") or "all")
            return {"list": self.assets.expose(owner, story, items)}
        if route == "link":
            req = query.get("requestId")
            require(req, "缺少请求标识")
            receipt = self.store.get_link(owner, req)
            require(receipt, "未找到该建链请求", 404)
            return receipt
        try:
            page = int(query.get("page", "1"))
            size = int(query.get("size", "30"))
        except ValueError:
            raise Problem(400, "分页参数无效") from None
        require(1 <= size <= 100 and 1 <= page <= 10**9, "分页参数无效")
        start, end = query.get("start", ""), query.get("end", "")
        check_dates(start, end)
        output = query.get("output", "")
        require(output in ("", "csv") or route == "catalog" and output in ("ids", "codes"), "不支持的导出格式")
        recent = query.get("recent", "")
        require(recent in ("", "24", "168"), "请选择近 24 小时或近 7 天")
        board = query.get("board", "")
        require(not board or route == "catalog" and board in toplists.BOARDS, "请选择有效的官网榜单")
        scope = None if access["allReports"] else owner
        if route == "effects":
            require(start and end, "请选择统计起止日期")
            return aggregate(self.store, scope, current=owner, name=actor,
                             dims=query.get("dims", "story").split(","), start=start, end=end,
                             q=query.get("q", ""), page=page, size=size, export=output == "csv")
        if route == "links" and query.get("mine") == "1":
            scope = owner
        return self.store.list_rows(route, scope,
                                    output=output, actor=owner, recent=recent, tag=query.get("tag", ""), board=board,
                                    code=query.get("code", ""), story=query.get("storyId", ""),
                                    refund=query.get("refund") == "1",
                                    page=page, size=size, start=start, end=end,
                                    q=query.get("q", ""), language=query.get("language", ""),
                                    status=query.get("status", ""), link_id=query.get("linkId", ""))
