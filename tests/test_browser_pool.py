"""Pool invariants. Fixtures use memory-only workers and private loopback mTLS."""
import asyncio
import hashlib
import ipaddress
import os
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, patch

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from features.browser_identities import agent, pool

PROXY = dict(host="127.0.0.1", port=9988)


class InMemoryRuntime:
    def __init__(self):
        self.active = set()

    def inspect(self, pid):
        return dict(profile_id=pid, state="running" if pid in self.active else "stopped")

    def ensure(self, profile, proxy):
        self.active.add(profile["id"])
        return self.inspect(profile["id"])

    def stop(self, pid):
        self.active.discard(pid)
        return self.inspect(pid)


class PoolTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(pool, "_healthy", return_value=True))
        self.runtime = pool.Pool(self.root, {"local_capacity": 1})
        self.runtime.local = InMemoryRuntime()

    def test_default_remains_local(self):
        with patch.dict(os.environ, BROWSER_POOL_CONFIG=""):
            self.assertIsInstance(pool.configured_runtime(self.root / "new"), pool.Runtime)

    def test_managed_exit_uses_live_binding_and_keeps_secrets_local(self):
        from features.browser_identities.hk_link import ExitServer
        p = self.runtime
        remote = Mock(managed_exit=True, direct=True)
        remote.call.return_value = dict(result=dict(profile_id="a", state="running"))
        p.workers["remote"] = ("HK", 3, remote)
        with p._db() as db:
            db.execute("INSERT INTO placement VALUES('a','remote','store','stopped')")
        p.local.is_firefox_pilot = lambda pid: pid == "a"
        p.ensure({"id": "a", "ua": "sample"}, dict(PROXY, password="private"))
        remote.call.assert_called_once_with("ensure", id="a", storage_id="store",
                                            ua="sample", firefox=True)
        self.assertEqual(p.display_route("a"), ("HK", True))
        with patch("features.browser_identities.hk_link.tls_context"):
            relay = ExitServer(p, Mock(), dict(tls={}, exit_port=19781))
        profile = dict(proxy_id="approved", desired="running")
        relay.store.runtime_config.return_value = profile, dict(PROXY, id="approved")
        with patch("features.browser_identities.hk_link.check_peer") as check:
            self.assertEqual(relay.proxy("a", "store", None)["port"], PROXY["port"])
            check.assert_called_once_with(None, remote.pin)
            for pid, storage in [("other", "store"), ("a", "wrong")]:
                with self.assertRaises(PermissionError):
                    relay.proxy(pid, storage, None)
            profile.update(desired="stopped")
            with self.assertRaises(PermissionError):
                relay.proxy("a", "store", None)
            profile.update(desired="running", proxy_id="changed")
            with self.assertRaises(PermissionError):
                relay.proxy("a", "store", None)

    def test_capacity_is_concurrent_not_lifetime(self):
        pool1 = self.runtime
        pool1.ensure({"id": "a"}, PROXY)
        with self.assertRaises(RuntimeError):
            pool1.ensure({"id": "b"}, PROXY)
        pool1.stop("a")
        pool1.ensure({"id": "b"}, PROXY)
        stats = pool1.nodes()[0]
        self.assertEqual((2, 1, 0), (stats["assigned"], stats["running"], stats["reserved"]))
        self.assertEqual(pool1.pause("local", True)["running"], 1)
        pool2 = pool.Pool(self.root, {"local_capacity": 1})
        pool2.local = pool1.local
        self.assertTrue(pool2.nodes()[0]["paused"])
        self.assertEqual("running", pool2.inspect("b")["state"])
        pool2.stop("b")
        with self.assertRaises(RuntimeError):
            pool2.ensure({"id": "c"}, PROXY)
        self.assertEqual("running", pool2.ensure({"id": "a"}, PROXY)["state"])

    def test_racing_requests_and_uncertain_outcome(self):
        gate = threading.Barrier(2)
        self.runtime.local.ensure = lambda *_: (_ for _ in ()).throw(TimeoutError())

        def attempt(pid):
            gate.wait(timeout=3)
            try:
                self.runtime.ensure({"id": pid}, PROXY)
            except TimeoutError:
                return pid
            except RuntimeError:
                return None

        with ThreadPoolExecutor(max_workers=2) as executor:
            winners = list(filter(None, executor.map(attempt, ("a", "b"))))
        self.assertEqual(1, len(winners))
        self.assertEqual(1, self.runtime.nodes()[0]["reserved"])
        self.runtime.inspect(winners[0])
        self.assertEqual(0, self.runtime.nodes()[0]["reserved"])

    def test_existing_local_profile_is_not_migrated(self):
        (self.root / hashlib.sha256(b"existing").hexdigest()[:24] / "home").mkdir(parents=True)
        self.runtime.pause("local", True)
        self.assertEqual("local", self.runtime.inspect("existing")["node_id"])
        self.assertEqual("local", self.runtime.ensure({"id": "existing"}, PROXY)["node_id"])


def issue_certificates(root):
    # A fixture CA with separate client and server certificates. No real credentials.
    now = datetime.now(timezone.utc)
    keys, certificates, pin = {}, {}, {}
    for name in ["ca", "operator", "worker"]:
        key = keys[name] = ec.generate_private_key(ec.SECP256R1())
        subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
        issuer = subject if name == "ca" else certificates["ca"].subject
        cert = certificates[name] = (
            x509.CertificateBuilder().serial_number(x509.random_serial_number())
            .subject_name(subject).issuer_name(issuer).public_key(key.public_key())
            .not_valid_before(now - timedelta(minutes=1)).not_valid_after(now + timedelta(minutes=30))
            .add_extension(x509.BasicConstraints(ca=name == "ca", path_length=None), critical=True)
            .add_extension(x509.SubjectAlternativeName(
                [x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), critical=False)
            .sign(keys["ca"], hashes.SHA256()))
        (root / f"{name}.crt").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
        (root / f"{name}.key").write_bytes(key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
        pin[name] = cert.fingerprint(hashes.SHA256()).hex()
    return pin


class RemoteWorkerTests(unittest.IsolatedAsyncioTestCase):
    async def test_bound_proxy_picks_source_for_traffic_and_probe(self):
        from features.browser_identities.hk_link import ExitServer, Upstream
        from features.browser_identities.supervisor import Supervisor
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        pins = issue_certificates(root)
        host = "127.0.0.1"

        def tls(name):
            return dict(ca=str(root / "ca.crt"), cert=str(root / f"{name}.crt"),
                        key=str(root / f"{name}.key"))

        async def serve(callback, **opts):
            server = await asyncio.start_server(callback, host, 0, **opts)
            await self.enterAsyncContext(server)
            return server.sockets[0].getsockname()[1]

        calls = []
        async def proxy(reader, writer):
            try:
                h = await reader.readuntil(b"\r\n\r\n")
                calls.append((writer.get_extra_info("sockname")[1], h, await reader.readexactly(3)))
                writer.write(b"OK")
                await writer.drain()
            finally:
                writer.close()

        regular, local = await serve(proxy), await serve(proxy)
        edge = dict(host=host, port=local)
        worker = agent.Worker(root / "worker-data", pins["operator"])
        port = await serve(worker.handle, ssl=pool.tls_context(tls("worker"), server=True))
        config = dict(tls=tls("operator"), exit_port=0, local_capacity=0,
                      workers=[dict(id="hk", host=host, port=port, sha256=pins["worker"], capacity=2,
                                    managed_exit=True, worker_exits={"edge": edge})])
        p = pool.Pool(root / "profiles", config)
        with p._db() as db:
            db.execute("INSERT INTO placement VALUES('p','hk',?,'running')", (worker.storage_id,))
        store = Mock()
        server = await ExitServer(p, store, config).start()
        await self.enterAsyncContext(server)
        settings = dict(tls=tls("worker"), exit_port=server.sockets[0].getsockname()[1],
                        manager_sha256=pins["operator"])
        with self.assertRaises(ValueError):
            Upstream(dict(settings, worker_exits={"edge": edge}), worker.storage_id)
        upstream = worker.upstream = Upstream(dict(settings, probe_ca_file=tls("worker")["ca"]),
                                              worker.storage_id)
        self.assertTrue(upstream.probe_tls.check_hostname)
        # Inject the private fixture explicitly. Production config requires public proxy IPs.
        upstream.exits["edge"] = edge
        relay = await serve(lambda r, w: upstream("p", r, w))

        async def request(name, dest):
            store.runtime_config.return_value = (dict(desired="running", proxy_id=name),
                                                 dict(id=name, host=host, port=dest))
            r, w = await asyncio.open_connection(host, relay)
            try:
                w.write(b"CONNECT example.com:443 HTTP/1.1\r\nProxy-Authorization: bad\r\n\r\nxyz")
                await w.drain()
                return await asyncio.wait_for(r.read(2), 4)
            finally:
                w.close()

        self.assertEqual(await request("regular", regular), b"OK")
        self.assertEqual(await request("edge", local), b"OK")
        self.assertEqual(await request("edge", regular), b"")
        self.assertEqual([c[0] for c in calls], [regular, local])
        self.assertTrue(all(b"bad" not in h and data == b"xyz" for _, h, data in calls))
        sup = Supervisor(store, p, None, None, "https://example.org/check")
        with patch("features.browser_identities.supervisor.measure_exit",
                   return_value=("198.51.100.1", "GB")) as check:
            await sup.probe(dict(id="edge", **edge))
            self.assertEqual(check.await_args.args[1], edge)
            self.assertIn("cloudflare.com", check.await_args.args[2])
            store.set_proxy_health.assert_called_with("edge", "198.51.100.1", "GB")
            del upstream.exits["edge"]
            await sup.probe(dict(id="edge", **edge))
            store.set_proxy_health.assert_called_with("edge", error="unreachable")
            self.assertEqual(check.await_count, 1)
        self.assertEqual(await request("edge", local), b"")
        self.assertEqual(len(calls), 2)
        upstream.exits.clear()
        self.assertEqual(await request("regular", regular), b"OK")

    async def test_pinned_tls_placement_offline_and_replacement(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        pins = issue_certificates(root)
        self.enterContext(patch.object(pool, "_healthy", return_value=True))
        self.enterContext(patch.object(agent, "_healthy", return_value=True))

        def tls(name):
            return {"ca": str(root / "ca.crt"), "cert": str(root / f"{name}.crt"),
                    "key": str(root / f"{name}.key")}

        worker = agent.Worker(root / "worker-data", pins["operator"])
        worker.runtime = InMemoryRuntime()
        host = "127.0.0.1"
        server = await asyncio.start_server(
            worker.handle, host, 0, ssl=pool.tls_context(tls("worker"), server=True))
        async with server:
            remote = dict(id="cpu-2", host=host, port=server.sockets[0].getsockname()[1],
                          capacity=2, sha256=pins["worker"])
            config = {"local_capacity": 1, "workers": [remote], "tls": tls("operator")}
            manager = pool.Pool(root / "db", config)
            await asyncio.to_thread(manager.pause, "local", True)
            profile = {"id": "a", "ua": "fixture"}
            result = await asyncio.to_thread(manager.ensure, profile, PROXY)
            self.assertEqual("cpu-2", result["node_id"])
            self.assertIn("a", worker.runtime.active)
            await asyncio.to_thread(manager.pause, "local", False)
            restarted = pool.Pool(root / "db", config)
            restarted.local = InMemoryRuntime()
            self.assertEqual("cpu-2", (await asyncio.to_thread(restarted.inspect, "a"))["node_id"])
            # Substitute only the final local Unix socket on Windows. The
            # stream between manager and worker still uses real mutual TLS.
            async def fake_rfb(reader, writer):
                writer.write(b"RFB 003.008\n")
                writer.write(await reader.readexactly(4))
                await writer.drain()
                writer.close()

            async with await asyncio.start_server(fake_rfb, host, 0) as desktop:
                async def unix_fixture(path):
                    return await asyncio.open_connection(host, desktop.sockets[0].getsockname()[1])

                worker.runtime.target = lambda pid, view_only: ("fixture", 0, "viewer" if view_only else "ctrl")
                with patch.object(agent.asyncio, "open_unix_connection", unix_fixture, create=True):
                    reader, writer, role = await restarted.open_desktop("a", True)
                    self.assertEqual("viewer", role)
                    self.assertEqual(b"RFB 003.008\n", await reader.readexactly(12))
                    writer.write(b"test")
                    await writer.drain()
                    self.assertEqual(b"test", await reader.readexactly(4))
                    writer.close()
                    await writer.wait_closed()
            remote["sha256"] = "0" * 64
            wrong_server = pool.Pool(root / "db", config)
            with self.assertRaises(OSError):
                await asyncio.to_thread(wrong_server.inspect, "a")
            worker.pin = "0" * 64
            self.assertFalse((await asyncio.to_thread(restarted.nodes))[1]["healthy"])
            worker.pin = pins["operator"]
            worker.storage_id = "different-disk"
            self.assertFalse((await asyncio.to_thread(restarted.nodes))[1]["healthy"])
            with self.assertRaises((OSError, RuntimeError)):
                await asyncio.to_thread(restarted.ensure, profile, PROXY)
        with self.assertRaises(OSError):
            await asyncio.to_thread(restarted.ensure, profile, PROXY)
        self.assertFalse(restarted.local.active)
        self.assertEqual("local", (await asyncio.to_thread(restarted.ensure, {"id": "b"}, PROXY))["node_id"])
        with patch.dict(os.environ, BROWSER_POOL_CONFIG=""):
            removed = pool.configured_runtime(root / "db")
        removed.local = restarted.local
        self.assertEqual("running", removed.inspect("b")["state"])
        self.assertFalse(removed.nodes()[1]["healthy"])
        with self.assertRaises(RuntimeError):
            removed.inspect("a")


if __name__ == "__main__":
    unittest.main()
