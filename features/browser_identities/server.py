"""Single-loop browser manager. Public access is via the same-origin nginx route."""
import asyncio
import hashlib
import logging
import os
import re
from pathlib import Path

import aiohttp
from aiohttp import web

from .gateway import Gateway
from .store import DomainError, Store, require
from .supervisor import Supervisor

PREFIX = "/api/browser"
LOG = logging.getLogger("browser-manager")


@web.middleware
async def errors(request, handler):
    try:
        response = await handler(request)
    except DomainError as exc:
        response = web.json_response({"error": exc.message}, status=exc.status)
    except web.HTTPException:
        raise
    except Exception as exc:
        LOG.warning("browser operation failed type=%s", type(exc).__name__)
        response = web.json_response({"error": "服务异常，请核实操作结果后重试"}, status=503)
    if not response.prepared:
        response.headers["Cache-Control"] = "private, no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
    return response


class Manager:
    def __init__(self, storage, runtime, origin, check_url, auth_url):
        self.store, self.runtime = storage, runtime
        self.origin, self.check_url, self.auth_url = origin.rstrip("/"), check_url, auth_url
        self.gateway = Gateway(storage, runtime)

    async def lifespan(self, _app):
        async with aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar(), trust_env=False,
                                         timeout=aiohttp.ClientTimeout(total=6)) as client:
            self.client = client
            exit_service = None
            if getattr(self.runtime, "exit_config", None):
                from .hk_link import ExitServer
                exit_service = await ExitServer(self.runtime, self.store,
                                                self.runtime.exit_config).start()
            self.supervisor = Supervisor(self.store, self.runtime, self.gateway, client, self.check_url)
            worker = asyncio.create_task(self.supervisor.run())
            try:
                yield
            finally:
                if exit_service:
                    exit_service.close()
                    await exit_service.wait_closed()
                worker.cancel()
                await asyncio.gather(worker, return_exceptions=True)
                await self.supervisor.shutdown()

    async def authenticate(self, cookie):
        require(cookie, "请先登录 AI 后台", 401)
        try:
            async with self.client.get(self.auth_url, headers={"Cookie": cookie},
                                       allow_redirects=False) as reply:
                require(reply.status != 401, "登录已失效，请重新登录", 401)
                require(reply.status != 403, "请联系管理员开通浏览器身份权限", 403)
                require(reply.status == 200, "暂时无法确认登录权限", 503)
                actor = (await reply.json())["actor"]
        except (aiohttp.ClientError, ValueError, KeyError, TypeError, asyncio.TimeoutError):
            raise DomainError(503, "暂时无法确认登录权限") from None
        require(actor.get("id") and actor.get("tenant") and isinstance(actor.get("admin"), bool),
                "无法确认当前用户", 403)
        return actor

    def get_profile(self, actor, pid):
        return self.store.dispatch(actor, "GET", "/profiles/" + pid)["profile"]

    async def handle(self, req):
        path = "/" + req.match_info["op"]
        method = req.method
        require(method in ("GET", "POST", "PUT", "PATCH", "DELETE"), "不支持此请求", 405)
        if method != "GET" or path == "/stream":
            require(req.headers.get("Origin") == self.origin, "仅接受同源请求", 403)
        cookie = req.headers.get("Cookie", "")
        actor = await self.authenticate(cookie)
        session = hashlib.sha256(cookie.encode()).hexdigest()
        if path == "/stream" and method == "GET":
            async def validate(link):
                current = await self.authenticate(cookie)
                require(current["id"] == link.actor["id"] and current["admin"] == link.actor["admin"],
                        "权限已变更", 403)
                require(self.get_profile(current, link.profile)["state"] == "running",
                        "浏览器状态已改变", 409)
            return await self.gateway.websocket(req, actor, session, validate)

        if method == "GET" and path == "/session":
            return web.json_response({"actor": actor, "default_browser": self.store.default_browser})
        data = {}
        if method != "GET" and req.can_read_body:
            require(req.content_type == "application/json", "请求格式不支持", 415)
            try:
                data = await req.json()
            except (ValueError, TypeError):
                raise DomainError(400, "请求内容无效") from None
            require(isinstance(data, dict), "请求参数无效")
        if method == "GET":
            data = dict(req.query)
        if path == "/workers" or path.startswith("/workers/"):
            require(actor["admin"], "仅管理员可查看运行节点", 403)
            require(hasattr(self.runtime, "nodes"), "本机运行，未启用多节点管理", 409)
            if method == "GET" and path == "/workers":
                return web.json_response({"items": await asyncio.to_thread(self.runtime.nodes)})
            node = re.fullmatch(r"/workers/([a-zA-Z0-9_.-]+)", path)
            require(method == "PATCH" and node and isinstance(data.get("paused"), bool), "节点操作无效")
            try:
                item = await asyncio.to_thread(self.runtime.pause, node[1], data["paused"])
            except KeyError:
                raise DomainError(404, "运行节点不存在") from None
            self.store.audit(actor, "worker.pause" if data["paused"] else "worker.resume", node[1])
            return web.json_response({"item": item})
        profile_action = re.fullmatch(r"/profiles/([a-z0-9_-]+)/([a-z-]+)", path)
        check = re.fullmatch(r"/proxies/([a-z0-9_-]+)/check", path)
        if profile_action:
            pid, action = profile_action.groups()
            profile = self.get_profile(actor, pid)
            if method == "POST" and action == "connections":
                route = getattr(self.runtime, "display_route", None)
                node, direct = route(pid) if route else ("", False)
                grant = self.gateway.issue(profile, actor, session, data)
                return web.json_response(dict(grant, runtime_node=node, direct_display=direct))
            if method == "GET" and action == "control":
                return web.json_response(self.gateway.status(pid, session, data.get("connection_id")))
            if method == "POST" and action == "stop":
                controller = self.gateway.room(pid).controller
                if controller and controller.actor["id"] != actor["id"]:
                    raise DomainError(409, "请等待当前操作人释放或由管理员先接管")
        if method == "POST" and check:
            pid = check.group(1)
            proxy = self.store.proxy_config(actor, pid)
            result = await self.supervisor.probe(proxy)
            self.store.audit(actor, "proxy.check", pid, result["health"])
            return web.json_response({"proxy": result})

        result = self.store.dispatch(actor, method, path, data)
        if profile_action and method == "POST" and action in ("start", "stop"):
            if action == "stop":
                self.gateway.disconnect(pid)
            self.supervisor.notify(pid)
        listing = method == "GET" and path == "/profiles"
        if listing or "profile" in result:
            local = getattr(self.runtime, "local", self.runtime)
            windows = getattr(local, "is_windows_pilot", None)
            firefox = getattr(local, "is_firefox_pilot", None)
            for p in (result["items"] if listing else [result["profile"]]):
                if listing:
                    if hasattr(self.runtime, "display_route"):
                        p["runtime_node"], p["direct_display"] = self.runtime.display_route(p["id"])
                    p["controller"] = self.gateway.status(p["id"])["controller"]
                if firefox and firefox(p["id"]):
                    p["firefox_pilot"] = True
                elif windows and windows(p["id"]):
                    p["windows_pilot"] = True
        return web.json_response(result)

    async def drain(self, _app):
        for pid in list(self.gateway.rooms):
            self.gateway.disconnect(pid)

    def application(self):
        app = web.Application(middlewares=[errors], client_max_size=2 * 1024 * 1024)
        app.cleanup_ctx.append(self.lifespan)
        app.on_shutdown.append(self.drain)
        app.router.add_route("*", PREFIX + "/{op:.*}", self.handle)
        return app


def main():
    from .pool import configured_runtime
    import fcntl
    os.umask(0o077)
    root = Path(os.environ["BROWSER_DATA"])
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    with open(root / "manager.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        manager = Manager(Store(root), configured_runtime(root / "profiles"),
                          os.getenv("BROWSER_ORIGIN", "https://ai.yingliangads.com"),
                          os.getenv("BROWSER_EGRESS_CHECK_URL", "https://www.cloudflare.com/cdn-cgi/trace"),
                          "http://127.0.0.1:8787/api/ui/browser-session")
        web.run_app(manager.application(), host="127.0.0.1", port=18995, access_log=None)


if __name__ == "__main__":
    main()
