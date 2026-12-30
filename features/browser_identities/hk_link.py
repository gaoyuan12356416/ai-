"""Private relay with a manager-authorized choice of proxy source per connection."""
import asyncio
import ipaddress
import json
import ssl

from .node.relay import forward, pump
from .pool import _response, check_peer, frame, tls_context
from .runtime import _proxy_config


class ExitServer:
    def __init__(self, pool, store, config):
        self.pool, self.store = pool, store
        self.ctx = tls_context(config["tls"], server=True)
        self.port = int(config["exit_port"])

    async def start(self):
        return await asyncio.start_server(self.handle, "127.0.0.1", self.port,
                                          ssl=self.ctx, ssl_handshake_timeout=7)

    def proxy(self, pid, storage_id, cert):
        from .store import DomainError
        # Never accept a destination or credential from a worker. Only the
        # enrolled, active identity's current exit may be reached.
        row = self.pool.placement(pid)
        if not row or row["storage_id"] != storage_id or row["state"] not in ("reserved", "running"):
            raise PermissionError("no active placement")
        remote = self.pool.workers[row["node"]][2]
        if not remote or not remote.managed_exit:
            raise PermissionError("not a managed worker")
        check_peer(cert, remote.pin)
        try:
            profile, proxy = self.store.runtime_config(pid)
        except DomainError:
            raise PermissionError("inactive exit") from None
        if profile["desired"] != "running" or proxy["id"] != profile["proxy_id"]:
            raise PermissionError("profile not active")
        cfg = _proxy_config(proxy)
        edge = self.pool.exit_worker(proxy)
        if edge:
            if edge is not remote:
                raise PermissionError("wrong exit worker")
            cfg["worker_exit"] = proxy["id"]
        return cfg

    async def handle(self, reader, writer):
        try:
            header = await asyncio.wait_for(reader.readline(), 6)
            if len(header) > 1024:
                return
            request = json.loads(header)
            cfg = await asyncio.to_thread(self.proxy, request["id"], request["storage_id"],
                                          writer.get_extra_info("ssl_object"))
            # v1 peers still use the ordinary manager relay. A worker-only
            # exit must never silently use a different authorization source.
            key = cfg.get("worker_exit")
            if request.get("routes") is True:
                writer.write(frame(dict(ok=True, worker_exit=key)))
                await writer.drain()
            if key:
                return
            auth = (cfg["username"] + ":" + cfg["password"]).encode() if cfg["username"] else b""
            tls = ssl.create_default_context() if cfg["protocol"] == "https" else None
            await forward(reader, writer, cfg, auth, tls)
        except (OSError, ValueError, TypeError, KeyError, RuntimeError, asyncio.TimeoutError):
            pass
        finally:
            writer.close()


class Upstream:
    def __init__(self, config, storage_id):
        self.ctx = tls_context(config["tls"])
        self.pin = config["manager_sha256"]
        self.storage_id = storage_id
        self.port = int(config["exit_port"])
        # The worker's Python can lack a default CA store. Keep public HTTPS
        # verification independent of the private worker/manager trust chain.
        self.probe_tls = (ssl.create_default_context(cafile=config["probe_ca_file"])
                          if config.get("probe_ca_file") else True)
        self.exits = {}
        for key, endpoint in config.get("worker_exits", {}).items():
            target = _proxy_config(endpoint)
            if (not key or target["username"] or target["protocol"] != "http"
                    or not ipaddress.ip_address(target["host"]).is_global):
                raise ValueError("expected an enrolled public IP-authenticated proxy")
            self.exits[key] = target

    async def __call__(self, pid, reader, writer):
        peer, tasks = None, []
        try:
            # Don't pay for a mutual TLS connection on a readiness check.
            if self.exits:
                data = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 15)
            else:
                data = await asyncio.wait_for(reader.read(65536), 15)
            if not data:
                return
            src, peer = await asyncio.wait_for(
                asyncio.open_connection("127.0.0.1", self.port, ssl=self.ctx), 9)
            check_peer(peer.get_extra_info("ssl_object"), self.pin)
            peer.write(frame({"id": pid, "storage_id": self.storage_id, "routes": bool(self.exits)}) + data)
            await peer.drain()
            if self.exits:
                route = _response(await asyncio.wait_for(src.readline(), 10))["worker_exit"]
                if route is not None:
                    peer.close()
                    await forward(reader, writer, self.exits[route], b"", None, headers=data)
                    return
            tasks = [asyncio.create_task(pump(reader, peer)), asyncio.create_task(pump(src, writer))]
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        except (OSError, RuntimeError, KeyError, ValueError, TypeError, asyncio.TimeoutError,
                asyncio.IncompleteReadError, asyncio.LimitOverrunError):
            pass
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            if peer:
                peer.close()
            writer.close()
