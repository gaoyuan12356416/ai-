"""Optional private worker. Run on its own CPU host with an operator JSON file:

python -m features.browser_identities.agent /etc/browser-worker.json

{"bind":"10.0.0.3","port":9443,"root":"/mnt/data-disk/browser-worker/profiles",
 "manager_sha256":"<DER manager certificate SHA-256 in hex>",
 "tls":{"ca":"/etc/worker/ca.pem","cert":"/etc/worker/agent.crt","key":"/etc/worker/agent.key"}}

Restrict the private listener to the one manager. Back up the root and its
.worker-id together. No public proxy, Docker control socket, or web API is exposed.
"""
import asyncio
import ipaddress
import json
import os
import secrets
import sys
from pathlib import Path

from .pool import _healthy, check_peer, frame, tls_context
from .runtime import Runtime


async def _copy(reader, writer):
    while chunk := await reader.read(65536):
        writer.write(chunk)
        await writer.drain()


async def _bridge(client_reader, client_writer, path, password):
    remote_reader, remote_writer = await asyncio.open_unix_connection(path)
    tasks = []
    try:
        client_writer.write(frame(dict(ok=True, password=password)))
        await client_writer.drain()
        tasks = [asyncio.create_task(_copy(client_reader, remote_writer)),
                 asyncio.create_task(_copy(remote_reader, client_writer))]
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        remote_writer.close()


def _worker_id(root):
    root.mkdir(parents=True, mode=0o700, exist_ok=True)
    path = root / ".worker-id"
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        pass
    else:
        with os.fdopen(fd, "w") as output:
            output.write(secrets.token_hex(24))
    key = path.read_text().strip()
    if len(key) != 48:
        raise RuntimeError("请核实原工作节点的数据目录")
    return key


class Worker:
    def __init__(self, root, manager_pin, config=None):
        self.pin = manager_pin
        self.storage_id = _worker_id(root)
        self.runtime = Runtime(root)
        self.upstream = None
        self.writers = {}
        if config and config.get("assets"):
            from .oci import OCIRuntime
            from .hk_link import Upstream
            self.runtime = OCIRuntime(root, config["assets"])
            self.upstream = Upstream(config, self.storage_id)

    async def handle(self, reader, writer):
        # One authenticated request per connection. No commands, files, addresses
        # or operation names are forwarded to a shell or arbitrary dispatcher.
        streaming, controlling = False, None
        try:
            check_peer(writer.get_extra_info("ssl_object"), self.pin)
            raw = await asyncio.wait_for(reader.readline(), 10)
            if not raw.endswith(b"\n") or len(raw) > 16384:
                return
            request = json.loads(raw)
            if not isinstance(request, dict):
                return
            op = request["op"]
            if op == "health":
                healthy = (self.runtime.healthy() if self.upstream else
                           await asyncio.to_thread(_healthy, self.runtime))
                writer.write(frame(dict(ok=healthy, storage_id=self.storage_id)))
            elif op == "probe_exit" and self.upstream is not None:
                # No caller-provided destination or arbitrary check URLs.
                import aiohttp
                from .supervisor import measure_exit
                target = self.upstream.exits[request["key"]]
                try:
                    connector = aiohttp.TCPConnector(ssl=self.upstream.probe_tls)
                    async with aiohttp.ClientSession(connector=connector, trust_env=False,
                                                     cookie_jar=aiohttp.DummyCookieJar()) as session:
                        ip, country = await measure_exit(
                            session, target, "https://www.cloudflare.com/cdn-cgi/trace")
                    writer.write(frame(dict(ok=True, ip=ip, country=country)))
                except (aiohttp.ClientError, asyncio.TimeoutError, asyncio.IncompleteReadError):
                    writer.write(frame(dict(ok=False)))
            else:
                pid = request["id"]
                if (request["storage_id"] != self.storage_id or not isinstance(pid, str)
                        or not pid or len(pid) > 128):
                    return
                if op in ("desktop", "direct") and type(request["view_only"]) is bool:
                    if op == "direct" and not self.upstream:
                        return
                    path, _, password = await asyncio.to_thread(
                        self.runtime.target, pid, request["view_only"])
                    streaming = True
                    if not request["view_only"]:
                        controlling = pid
                        previous = self.writers.get(pid)
                        self.writers[pid] = asyncio.current_task()
                        if previous:
                            previous.cancel()
                            await asyncio.gather(previous, return_exceptions=True)
                    if op == "direct":
                        from .direct import direct
                        await direct(reader, writer, path, password, request["offer"])
                        return
                    await _bridge(reader, writer, path, password)
                    return
                if op == "ensure":
                    if self.upstream:
                        await self.runtime.listen(pid, self.upstream)
                        result = await asyncio.to_thread(self.runtime.ensure, dict(
                            id=pid, ua=request["ua"], firefox=request.get("firefox") is True))
                    else:
                        result = await asyncio.to_thread(
                            self.runtime.ensure, dict(id=pid, ua=request["ua"]), request["proxy"])
                elif op == "inspect":
                    result = await asyncio.to_thread(self.runtime.inspect, pid)
                    if self.upstream and result["running"]:
                        await self.runtime.listen(pid, self.upstream)
                elif op == "stop":
                    result = await asyncio.to_thread(self.runtime.stop, pid)
                    if self.upstream:
                        await self.runtime.unlisten(pid)
                else:
                    return
                writer.write(frame(dict(ok=True, result=result)))
            await writer.drain()
        except (OSError, RuntimeError, KeyError, TypeError, ValueError):
            if not streaming and not writer.is_closing():
                writer.write(frame(dict(ok=False)))
        finally:
            if controlling and self.writers.get(controlling) is asyncio.current_task():
                del self.writers[controlling]
            writer.close()


async def start(config):
    address = ipaddress.ip_address(config["bind"])
    if not address.is_private or address.is_unspecified or address.is_link_local:
        raise ValueError("工作节点仅可监听指定的内网地址")
    worker = Worker(Path(config["root"]).resolve(), config["manager_sha256"], config)
    return await asyncio.start_server(worker.handle, str(address), int(config["port"]),
                                      ssl=tls_context(config["tls"], server=True),
                                      ssl_handshake_timeout=6, limit=16384)


async def run(path):
    config = json.loads(Path(path).read_text(encoding="utf-8"))
    async with await start(config) as server:
        await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(run(sys.argv[1]))
