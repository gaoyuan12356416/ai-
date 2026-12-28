"""Opt-in real desktop smoke server for a disposable Docker host.

Run with python -m ... or PYTHONPATH=. python tests/browser_loopback.py in a
dedicated test environment. Requires BROWSER_FIXTURE_ROOT and BROWSER_NOVNC.
The first line of stdin must contain a random test secret. Never install as a
service. All sockets are loopback only. Test proxies never relay to the Internet.
"""
import asyncio
import contextlib
import json
import os
import sys
import tempfile
from pathlib import Path

from aiohttp import web

from features.browser_identities.pool import Pool
from features.browser_identities.server import Manager
from features.browser_identities.store import Store


async def start(app):
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    return runner, runner.addresses[0][1]


async def run(root, secret):
    auth, store = web.Application(), Store(root)
    runtime = Pool(root / "desktops", {"local_capacity": 2})
    actors = {name: dict(id="demo:" + name, tenant="demo", name=name, admin=name == "admin")
              for name in ("alice", "bob", "admin")}

    async def who(req):
        if req.cookies.get("test_session") != secret or req.cookies.get("test_actor") not in actors:
            raise web.HTTPUnauthorized()
        return web.json_response({"actor": actors[req.cookies["test_actor"]]})

    auth.router.add_get("/actor", who)
    async with contextlib.AsyncExitStack() as cleanup:
        runner, port = await start(auth)
        cleanup.push_async_callback(runner.cleanup)
        manager = Manager(store, runtime, "", "http://identity.test/where",
                          "http://127.0.0.1:%d/actor" % port)
        pids = []
        for i in (1, 2):
            async def proxy(reader, writer, seq=i):
                try:
                    header = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 10)
                    if header.startswith(b"GET http://identity.test/where "):
                        body = json.dumps({"ip": f"203.0.113.{seq}", "country": "JP"}).encode()
                        writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
                                     b"Connection: close\r\nContent-Length: %d\r\n\r\n" % len(body) + body)
                    elif header.startswith(b"GET http://identity.test/input "):
                        body = Path(__file__).with_name("browser_input.html").read_bytes()
                        writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/html; charset=utf-8\r\n"
                                     b"Connection: close\r\nContent-Length: %d\r\n\r\n" % len(body) + body)
                    else:
                        writer.write(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
                    await writer.drain()
                except (OSError, asyncio.IncompleteReadError, asyncio.TimeoutError):
                    pass
                finally:
                    writer.close()

            sock = await asyncio.start_server(proxy, "127.0.0.1", 0)
            cleanup.callback(sock.close)
            node = dict(host="127.0.0.1", port=sock.sockets[0].getsockname()[1],
                        country="JP", name=f"Local {i}")
            store.dispatch(actors["admin"], "POST", "/nodes", node)
            result = store.dispatch(actors["admin"], "POST", "/proxies/import",
                                    dict(scope="public", rows=[node]))
            qid = result["items"][0]["id"]
            store.set_proxy_health(qid, f"203.0.113.{i}", "JP")
            profile = store.dispatch(actors["alice"], "POST", "/profiles",
                                     dict(name=f"Demo {i}", country="JP", ua=f"Fixture/{i}",
                                          proxy_id=qid, ip_mode="existing"))["profile"]
            pids.append(profile["id"])
            cleanup.push_async_callback(asyncio.to_thread, runtime.stop, profile["id"])

        async def top(req):
            await who(req)
            return web.json_response({"authenticated": True, "user": actors[req.cookies["test_actor"]]})

        async def static(req):
            return web.FileResponse(Path("static") / req.path[1:])

        async def nav(req):
            return web.json_response([])

        site = manager.application()
        site.router.add_get("/api/ui/topbar", top)
        site.router.add_get("/navigation.json", nav)
        for name in ("browser-identities.html", "browser-identities.js", "browser-identities.css",
                     "quick-nav.js", "ui-topbar.js", "ui-topbar.css"):
            site.router.add_get("/" + name, static)
        site.router.add_static("/browser-client", os.environ["BROWSER_NOVNC"])
        runner, port = await start(site)
        manager.origin = f"http://127.0.0.1:{port}"
        cleanup.push_async_callback(runner.cleanup)
        print(json.dumps({"port": port, "profiles": pids}), flush=True)
        await asyncio.to_thread(sys.stdin.readline)


if __name__ == "__main__":
    token = sys.stdin.readline().strip()
    if len(token) < 36:
        raise SystemExit("missing isolated test session")
    os.environ["BROWSER_TRUSTED_PROXY_CIDRS"] = "127.0.0.1/32"
    with tempfile.TemporaryDirectory(dir=os.environ["BROWSER_FIXTURE_ROOT"]) as directory:
        asyncio.run(run(Path(directory), token))
