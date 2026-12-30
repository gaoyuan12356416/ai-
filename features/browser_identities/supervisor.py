"""Keep Chrome alive independently of the operator's browser and of publish jobs."""
import asyncio
import ipaddress
import json
import time
from collections import defaultdict

import aiohttp

from .runtime import _proxy_config
from .store import DomainError


async def measure_exit(session, proxy, check_url):
    """Probe an enrolled proxy from the same machine that will connect to it."""
    cfg = _proxy_config(proxy)
    host = cfg["host"]
    url = "{}://{}:{}".format(cfg["protocol"], "[" + host + "]" if ":" in host else host, cfg["port"])
    auth = None
    if cfg["username"]:
        auth = aiohttp.BasicAuth(cfg["username"], cfg["password"], encoding="utf-8")
    async with session.get(
        check_url, proxy=url, proxy_auth=auth, allow_redirects=False,
        timeout=aiohttp.ClientTimeout(total=12)
    ) as response:
        if response.status != 200:
            raise ValueError("probe failed")
        raw = bytearray()
        async for chunk in response.content.iter_chunked(4096):
            raw.extend(chunk)
            if len(raw) > 16384:
                raise ValueError("oversized probe response")
        if check_url.endswith("/cdn-cgi/trace"):
            values = dict(part.split("=", 1) for part in raw.decode().splitlines() if "=" in part)
            cc = values.get("loc", "")
        else:
            values = json.loads(raw)
            cc = values.get("country_code") or values.get("country", "")
        address = str(ipaddress.ip_address(values["ip"]))
    return address, cc


class Supervisor:
    def __init__(self, store, runtime, gateway, session, check_url):
        self.store, self.runtime, self.gateway = store, runtime, gateway
        self.session, self.check_url = session, check_url
        self.wake = asyncio.Event()
        self.jobs = {}
        self.due = defaultdict(float)
        self.capacity = asyncio.Semaphore(4)
        self.check_limit = asyncio.Semaphore(8)
        self.restarts = {}

    async def probe(self, proxy):
        """The health URL is server-owned. Never fall back to a direct request."""
        try:
            lookup = getattr(self.runtime, "exit_worker", None)
            remote = lookup(proxy) if lookup else None
            async with self.check_limit:
                if remote is None:
                    address, cc = await measure_exit(self.session, proxy, self.check_url)
                else:
                    result = await asyncio.to_thread(remote.call, "probe_exit", key=proxy["id"])
                    address, cc = str(ipaddress.ip_address(result["ip"])), result["country"]
        except (ValueError, AttributeError, KeyError, TypeError, OSError, RuntimeError,
                asyncio.IncompleteReadError, aiohttp.ClientError, asyncio.TimeoutError):
            return self.store.set_proxy_health(proxy["id"], error="unreachable")
        return self.store.set_proxy_health(proxy["id"], address, cc)

    def notify(self, pid):
        self.due.pop(pid, None)
        self.wake.set()

    def _can_restart(self, pid):
        now = time.monotonic()
        events = [t for t in self.restarts.get(pid, []) if t > now - 300]
        self.restarts[pid] = events
        if len(events) >= 3:
            return False
        events.append(now)
        return True

    async def reconcile(self, profile):
        pid = profile["id"]
        async with self.capacity:
            try:
                if profile["desired"] == "stopped":
                    self.gateway.disconnect(pid)
                    result = await asyncio.to_thread(self.runtime.stop, pid)
                    if result["state"] != "stopped":
                        raise RuntimeError("stop not confirmed")
                    self.store.set_runtime(pid, "stopped")
                    self.restarts.pop(pid, None)
                    return
                current = await asyncio.to_thread(self.runtime.inspect, pid)
                if current["state"] == "stopped":
                    self.gateway.disconnect(pid)
                    if profile["state"] == "unknown" and pid in self.restarts:
                        self.store.set_runtime(pid, "error", "启动失败，请检查运行节点或代理")
                        return
                    if not self._can_restart(pid):
                        self.store.set_runtime(pid, "error", "实例多次退出，请检查节点")
                        return
                    self.store.set_runtime(pid, "starting")
                    try:
                        info, proxy = self.store.runtime_config(pid)
                        if info["desired"] != "running":
                            return
                        checked = await self.probe(proxy)
                        if checked["health"] != "ok":
                            self.store.set_runtime(pid, "error", "出口验证失败，请在代理池复检")
                            return
                        info, proxy = self.store.runtime_config(pid)
                        if info["desired"] != "running":
                            return
                    except DomainError:
                        self.store.set_runtime(pid, "error", "出口已变化或不可用，请复核配置")
                        return
                    current = await asyncio.to_thread(self.runtime.ensure, info, proxy)
                    self.gateway.room(pid).idle_since = time.monotonic()
                self.store.set_runtime(pid, current["state"])
            except Exception:
                # Do not start a replacement until Docker confirms the previous
                # instance has stopped. Keep exception bodies (possibly secrets) out.
                self.store.set_runtime(pid, "unknown", "运行节点状态待核实，保留原实例")
            finally:
                self.due[pid] = time.monotonic() + 25

    def step(self):
        self.gateway.expire()
        now = time.monotonic()
        for pid, task in list(self.jobs.items()):
            if task.done():
                if not task.cancelled():
                    task.exception()
                del self.jobs[pid]
        for p in self.store.profiles_for_runtime():
            pid = p["id"]
            if pid in self.jobs:
                continue
            state = p["state"]
            if p["desired"] == "stopped" and state in ("stopped", "unassigned", "error"):
                continue
            if state == "running" and p["idle_minutes"]:
                room = self.gateway.room(pid)
                if not room.links and now - room.idle_since >= p["idle_minutes"] * 60:
                    if self.store.idle_stop(pid, p["version"]):
                        self.notify(pid)
                        continue
            if state != "stopping" and now < self.due[pid]:
                continue
            self.jobs[pid] = asyncio.create_task(self.reconcile(p))

    async def run(self):
        while True:
            self.wake.clear()
            try:
                self.step()
            except Exception as exc:
                print("浏览器状态同步失败", type(exc).__name__, flush=True)
            try:
                await asyncio.wait_for(self.wake.wait(), 2)
            except asyncio.TimeoutError:
                pass

    async def shutdown(self):
        for pid in list(self.gateway.rooms):
            self.gateway.disconnect(pid)
        await asyncio.gather(*self.jobs.values(), return_exceptions=True)
