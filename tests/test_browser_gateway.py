"""Permissions, control leases, failures and idle timing without any real cloud or login."""
import asyncio
import os
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from features.browser_identities import access
from features.browser_identities.server import Manager
from features.browser_identities.store import DomainError, Store

ALICE = dict(id="tenant:a", tenant="tenant", name="Alice", admin=False)
BOB = dict(id="tenant:b", tenant="tenant", name="Bob", admin=False)
ADMIN = dict(id="tenant:c", tenant="tenant", name="Admin", admin=True)
ORIGIN = "https://ai.example.test"


class AccessTests(unittest.TestCase):
    def test_nav_dedup_and_cookie_auth(self):
        nav = access.navigation([{"key": "first", "items": []}])
        nav[-1]["items"][0]["enabled"] = False
        self.assertIs(nav, access.navigation(nav))
        self.assertEqual(2, len(nav))
        self.assertFalse(nav[-1]["items"][0]["enabled"])
        handler = SimpleNamespace(_cookies=lambda: {"sid": "real"})
        session = {"tenant_key": "tenant", "user_id": "a", "name": "Alice"}
        app = dict(load_session=lambda token: session if token == "real" else None,
                   SESSION_COOKIE_NAME="sid", has_module_permission=lambda s, k: k == access.MODULE,
                   navigation_item_access=lambda s, k, n: {"allowed": n[-1]["items"][0]["enabled"]},
                   load_navigation_config=lambda: nav)
        self.assertEqual(403, access.session_response(handler, app)[0])
        nav[-1]["items"][0]["enabled"] = True
        self.assertEqual((200, {"actor": ALICE}), access.session_response(handler, app))
        session["source"] = "api_token"
        self.assertEqual(401, access.session_response(handler, app)[0])
        session["source"] = "feishu"
        handler._cookies = lambda: {}
        self.assertEqual(401, access.session_response(handler, app)[0])


class FakeRuntime:
    def __init__(self):
        self.inspect_error = False
        self.started, self.stopped = [], []

    def inspect(self, pid):
        if self.inspect_error:
            raise RuntimeError
        return {"state": "running"}

    def stop(self, pid):
        self.stopped.append(pid)
        return {"state": "stopped"}

    def ensure(self, profile, proxy):
        self.started.append(profile["id"])
        return {"state": "running"}


class BrowserTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        with patch.dict(os.environ, BROWSER_TRUSTED_PROXY_CIDRS="192.0.2.0/24"):
            self.store = store = Store(tmp.name)
        self.node = dict(country="JP", name="Node", host="192.0.2.1", port=8081)
        store.dispatch(ADMIN, "POST", "/nodes", self.node)
        q = store.dispatch(ADMIN, "POST", "/proxies/import", {"scope": "public", "rows": [self.node]})
        qid = q["items"][0]["id"]
        store.set_proxy_health(qid, "203.0.113.1", "JP")
        p = store.dispatch(ALICE, "POST", "/profiles", dict(
            country="JP", proxy_id=qid, name="A", idle_minutes=2))["profile"]
        self.pid = p["id"]
        self.path = "/profiles/" + self.pid
        self.url = "/api/browser" + self.path
        store.dispatch(ALICE, "POST", self.path + "/start")
        store.set_runtime(self.pid, "running")
        self.profile = store.dispatch(ALICE, "GET", self.path)["profile"]
        self.runtime = FakeRuntime()

        async def lookup(req):
            a = {"sid=a": ALICE, "sid=b": BOB, "sid=c": ADMIN}.get(req.headers.get("Cookie"))
            if not a:
                raise web.HTTPUnauthorized()
            return web.json_response({"actor": a})

        auth = web.Application()
        auth.router.add_get("/auth", lookup)
        server = TestServer(auth)
        await server.start_server()
        self.addAsyncCleanup(server.close)
        self.manager = Manager(store, self.runtime, ORIGIN, "http://unused.invalid", str(server.make_url("/auth")))
        self.g = self.manager.gateway
        self.client = TestClient(TestServer(self.manager.application()))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)
        await asyncio.sleep(0.04)

    async def test_firefox_default_applies_only_at_first_creation(self):
        from features.browser_identities.runtime import Runtime, firefox_marker
        template = self.store.firefox_template
        template.parent.mkdir(exist_ok=True)
        local = self.runtime.local = Runtime(template.parent)
        client = self.client
        headers = {"Cookie": "sid=a", "Origin": ORIGIN}
        base = "/api/browser/profiles"

        async def create(token):
            result = await client.post(base, headers=headers, json=dict(
                country="US", name="draft", request_id=token))
            self.assertEqual(result.status, 200)
            return (await result.json())["profile"]

        old = await create("before")
        image = "sha256:" + "b" * 64
        template.write_text(image)
        session = await client.get("/api/browser/session", headers=headers)
        self.assertEqual((await session.json())["default_browser"], "firefox")
        self.assertEqual(old, await create("before"))
        edit = await client.patch(base + "/" + old["id"], headers=headers,
                                  json={"name": "old", "firefox_pilot": True})
        self.assertFalse((await edit.json())["profile"].get("firefox_pilot"))
        self.assertFalse(local.is_firefox_pilot(self.pid))
        new = await create("after")
        self.assertTrue(new["firefox_pilot"])
        self.assertEqual(new, await create("after"))
        marker = firefox_marker(template.parent, new["id"])
        self.assertEqual(marker.read_text().strip(), image)
        template.unlink()
        self.assertTrue(local.is_firefox_pilot(new["id"]))
        profiles = await (await client.get(base, headers=headers)).json()
        self.assertEqual([p["id"] for p in profiles["items"] if p.get("firefox_pilot")], [new["id"]])

    async def test_ownership_origin_and_auth(self):
        c = self.client
        self.assertEqual((await c.get(self.url)).status, 401)
        self.assertEqual((await c.get(self.url, headers={"Cookie": "sid=b"})).status, 404)
        self.assertEqual((await c.get(self.url, headers={"Cookie": "sid=a"})).status, 200)
        self.assertEqual((await c.get("/api/browser/workers", headers={"Cookie": "sid=a"})).status, 403)
        bad = {"Cookie": "sid=a", "Origin": "https://elsewhere.test"}
        self.assertEqual((await c.post(self.url + "/stop", headers=bad, json={})).status, 403)
        self.assertEqual((await c.get("/api/browser/stream", headers=bad)).status, 403)
        self.assertEqual((await c.post(self.url + "/connections", json={},
                          headers={"Cookie": "sid=b", "Origin": ORIGIN})).status, 404)
        self.assertFalse(self.runtime.stopped)

    async def test_one_time_tickets_and_fencing(self):
        g, p = self.g, self.profile
        emp = g.issue(p, ALICE, "s", {})
        self.assertEqual(emp["mode"], "control")
        with self.assertRaises(DomainError):
            g.redeem(emp["ticket"], ALICE, "another-session")
        link = g.redeem(emp["ticket"], ALICE, "s")
        with self.assertRaises(DomainError):
            g.redeem(emp["ticket"], ALICE, "s")
        stale = g.issue(p, ALICE, "s", {})
        self.assertEqual(stale["mode"], "view")
        with self.assertRaises(DomainError):
            g.issue(p, ALICE, "s", dict(stale, action="takeover"))
        admin = g.issue(p, ADMIN, "c", {})
        self.assertEqual(admin["mode"], "view")
        new = g.issue(p, ADMIN, "c", dict(admin, action="takeover"))
        self.assertTrue(link.dead)
        self.assertEqual(new["mode"], "control")
        with self.assertRaises(DomainError):
            g.issue(p, ALICE, "s", dict(stale, action="resume"))
        response = await self.client.post(self.url + "/stop", json={},
                                          headers={"Cookie": "sid=a", "Origin": ORIGIN})
        self.assertEqual(response.status, 409)
        g.issue(p, ADMIN, "c", dict(new, action="release"))
        self.assertEqual(g.issue(p, ALICE, "s", {"action": "reconnect"})["mode"], "view")
        self.assertEqual(g.status(self.pid)["controller"], "")

    async def test_idle_and_unknown(self):
        g, s = self.g, self.manager.supervisor
        token = g.issue(self.profile, ALICE, "s", {})
        g.room(self.pid).idle_since = time.monotonic() - 200
        s.step()
        self.assertEqual(self.store.profiles_for_runtime()[0]["desired"], "running")
        self.runtime.inspect_error = True
        await s.reconcile(self.profile)
        self.assertEqual(self.store.profiles_for_runtime()[0]["state"], "unknown")
        self.assertFalse(self.runtime.started)
        self.runtime.inspect_error = False
        await s.reconcile(self.profile)
        self.assertEqual(self.store.profiles_for_runtime()[0]["state"], "running")
        g.tickets[token["ticket"]].until = 0
        g.expire()
        self.assertFalse(g.room(self.pid).links)
        self.assertLess(time.monotonic() - g.room(self.pid).idle_since, 1)
        g.room(self.pid).idle_since -= 121
        s.step()
        self.assertEqual(self.store.profiles_for_runtime()[0]["desired"], "stopped")
