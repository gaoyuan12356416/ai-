"""Runtime boundary tests. Docker smoke is opt-in and never forwards requests."""
import asyncio
import base64
import contextlib
import json
import os
import queue
import socket
import struct
import subprocess
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

from features.browser_identities import runtime
from features.browser_identities.node.relay import upstream_headers


class RuntimeTests(unittest.TestCase):
    def test_docker_failure_is_unknown(self):
        with tempfile.TemporaryDirectory() as root:
            service = runtime.Runtime(root)
            with patch.object(subprocess, "run", side_effect=OSError):
                with self.assertRaises(RuntimeError):
                    service.inspect("a")
            with patch.object(subprocess, "run", return_value=subprocess.CompletedProcess(
                    [], 1, stderr="Error: No such object: aib-test-chrome")):
                self.assertEqual("stopped", service.inspect("a")["state"])

    def test_corrupt_or_foreign_container_never_removed(self):
        with tempfile.TemporaryDirectory() as root:
            service = runtime.Runtime(root)
            for unrelated in ("x", "another-name"):
                with patch.object(runtime, "_docker", return_value="a" * 64 + " exited " + unrelated) as cli:
                    with self.assertRaises(RuntimeError):
                        service.stop("a")
                    self.assertEqual(1, cli.call_count)

    def test_only_isolated_chrome_mounts_and_no_secrets_in_cli(self):
        with tempfile.TemporaryDirectory() as root, patch.object(os, "chown", create=True):
            service = runtime.Runtime(root)
            service.transient = Path(root) / "run"
            with service._locked("a") as desktop, patch.object(runtime, "_docker") as cli, \
                    patch.object(runtime, "_socket", return_value=True), \
                    patch.object(runtime, "_private_link") as link:
                cli.side_effect = ["relay-id", "chrome-id", "bridge-id"]
                desktop.enable_link.touch()
                desktop.create("sha256:fixture", {"password": "protected-credential"}, "private-UA")
                link.assert_called_once_with("chrome-id", "bridge-id")
                relay, chrome, bridge = [" ".join(call.args) for call in cli.call_args_list]
                self.assertIn("--network none", bridge)
                self.assertIn("dst=/egress,readonly", bridge)
                self.assertIn("--cap-drop ALL", bridge)
                self.assertNotIn("relay.json", bridge)
                self.assertNotIn("/home/browser", bridge)
                self.assertNotIn("--cap-add", chrome + bridge)
                self.assertIn("dst=/opt/browser/desktop.py,readonly", chrome)
                self.assertIn("--network none", chrome)
                self.assertIn("--pids-limit 768", chrome)
                self.assertIn("--pids-limit 32", relay)
                self.assertIn("--cap-drop ALL", chrome)
                self.assertIn("--read-only", chrome)
                self.assertNotIn("relay.json", chrome)
                self.assertNotIn("/home/browser", relay)
                self.assertNotIn("private-UA", chrome + relay)
                self.assertNotIn("protected-credential", chrome + relay + bridge)
                self.assertIn("dst=/egress,readonly", chrome)
                self.assertNotIn("docker.sock", chrome + relay)
                self.assertNotIn("--privileged", chrome + relay)

    def test_other_profiles_keep_their_original_transport(self):
        with tempfile.TemporaryDirectory() as root, patch.object(os, "chown", create=True):
            service = runtime.Runtime(root)
            service.transient = Path(root) / "run"
            with service._locked("a") as first:
                first.enable_link.touch()
            with service._locked("b") as second, patch.object(runtime, "_docker") as cli, \
                    patch.object(runtime, "_socket", return_value=True):
                second.create("sha256:fixture", {}, "ua")
                self.assertEqual(2, cli.call_count)
                self.assertNotIn("dst=/opt/browser/desktop.py", " ".join(cli.call_args.args))
                self.assertFalse(json.loads((second.tmp / "desktop.json").read_text())["private_link"])

    def test_native_firefox_preserves_disks_and_keeps_proxy_roles(self):
        with tempfile.TemporaryDirectory() as root, patch.object(os, "chown", create=True):
            node = runtime.Runtime(root)
            node.transient = Path(root) / "run"
            with node._locked("pilot") as desk, patch.object(runtime, "_docker") as cli, \
                    patch.object(runtime, "_socket", return_value=True), \
                    patch.object(runtime, "_private_link") as link:
                desk.windows.write_text("sha256:" + "1"*64)
                desk.firefox.write_text("latest")
                with self.assertRaises(RuntimeError):
                    desk.create("base", {}, "")
                cli.assert_not_called()
                native = "sha256:" + "2"*64
                desk.firefox.write_text(native)
                desk.enable_link.touch()
                self.assertTrue(node.is_firefox_pilot("pilot"))
                self.assertFalse(node.is_windows_pilot("pilot"))
                self.assertFalse(node.is_firefox_pilot("other"))
                cli.side_effect = ["relay", "browser", "bridge"]
                desk.create("base", {"password": "protected"}, "chrome-UA")
                link.assert_called_once_with("browser", "bridge")
                relay, browser, bridge = [" ".join(c.args) for c in cli.call_args_list]
                self.assertIn("base python3 /opt/browser/relay.py", relay)
                self.assertIn("base socat", bridge)
                self.assertIn(native, browser)
                self.assertIn("firefox-home,dst=/home/browser", browser)
                self.assertIn("--network none", browser)
                self.assertIn("seccomp=", browser)
                self.assertIn("--cap-drop ALL", browser)
                self.assertNotIn("relay.json", browser)
                self.assertNotIn("dst=/vm", browser)
                self.assertFalse(desk.home.exists())
                cfg = json.loads((desk.tmp / "desktop.json").read_text())
                self.assertTrue(cfg["native_firefox"] and cfg["private_link"])
                self.assertEqual("", cfg["ua"])
                self.assertNotIn("protected", str(cfg))
                desk.firefox.unlink()
                self.assertTrue(node.is_windows_pilot("pilot"))

    def test_windows_pilot_mounts_only_its_own_disk_and_fixed_egress(self):
        with tempfile.TemporaryDirectory() as root, patch.object(os, "chown", create=True):
            runtime_node = runtime.Runtime(root)
            runtime_node.transient = Path(root) / "run"
            with runtime_node._locked("win") as desktop, patch.object(runtime, "_docker") as cli, \
                    patch.object(runtime, "_socket", return_value=True):
                desktop.enable_link.touch()
                pinned = "sha256:" + "2" * 64
                desktop.windows.write_text(pinned)
                self.assertTrue(runtime_node.is_windows_pilot("win"))
                self.assertFalse(runtime_node.is_windows_pilot("other"))
                with self.assertRaises(RuntimeError):
                    desktop.create("old", {}, "")
                cli.assert_not_called()
                disk = desktop.home.parent / "windows" / "system.qcow2"
                disk.parent.mkdir()
                disk.touch()
                with self.assertRaises(RuntimeError):
                    desktop.create("old", {}, "")
                disk.with_name("firefox.iso").touch()
                desktop.create("old", {"password": "sensitive"}, "prior-UA")
                relay, guest = [" ".join(c.args) for c in cli.call_args_list]
                self.assertIn("old python3 /opt/browser/relay.py", relay)
                self.assertIn(pinned + " python3 /opt/pilot/desktop.py", guest)
                self.assertIn("--network none", guest)
                self.assertIn("--cap-drop ALL", guest)
                self.assertIn("dst=/egress,readonly", guest)
                self.assertIn("dst=/vm", guest)
                for value in ("/home/browser", "sensitive", "prior-UA", "relay.json",
                              "--privileged", "--publish", "--device", "--cap-add"):
                    self.assertNotIn(value, guest)
            with runtime_node._locked("other") as other:
                self.assertIsNone(other._guest())

    def test_only_two_distinct_isolated_sandboxes_can_be_joined(self):
        key = "none /var/run/docker/netns/abc01234abcd"
        for other, shared in [("host /var/run/docker/netns/default", False),
                              ("none /proc/1/ns/net", False), (key, True)]:
            with self.subTest(other=other), patch.object(runtime, "_docker", side_effect=[key, other]), \
                    patch.object(os.path, "samefile", side_effect=[False, False, shared]), \
                    patch.object(subprocess, "run") as run:
                with self.assertRaises(RuntimeError):
                    runtime._private_link("chrome", "bridge")
                run.assert_not_called()

    def test_proxy_credentials_and_destination_limits(self):
        incoming = (b"CONNECT identity.test:443 HTTP/1.1\r\nHost: identity.test\r\n"
                    b"Proxy-Authorization: client-value\r\n\r\n")
        sent = upstream_headers(incoming, b"user:pass")
        self.assertNotIn(b"client-value", sent)
        self.assertIn(b"Proxy-Authorization: Basic " + base64.b64encode(b"user:pass"), sent)
        self.assertEqual(sent.count(b"Proxy-Authorization:"), 1)
        for destination in (b"169.254.169.254", b"169.254.0.23", b"127.0.0.1", b"10.0.0.1",
                            b"localhost.", b"[::1]", b"metadata.tencentyun.com", b"2130706433"):
            with self.subTest(destination=destination), self.assertRaises(ValueError):
                upstream_headers(incoming.replace(b"identity.test", destination), b"")
        for bad in ("metadata.tencentyun.com", "169.254.0.23", "0.0.0.0", "8.8.8.8"):
            with self.assertRaises(RuntimeError):
                runtime._proxy_config(dict(host=bad, port=8080, username="user"))
        self.assertEqual("https", runtime._proxy_config(dict(
            host="8.8.8.8", port=443, protocol="https", username="user"))["protocol"])


class FixtureProxy(BaseHTTPRequestHandler):
    """Serve identity.test locally. Never connect to a destination or use DNS."""
    def log_message(self, *_):
        pass

    def do_CONNECT(self):
        self.send_error(403)

    def do_GET(self):
        url = urlsplit(self.path)
        if url.hostname != "identity.test":
            self.send_error(403)
            return
        self.send_response(200)
        body = b"ok"
        if url.path == "/network":
            body = (b"<script>location.replace(navigator.onLine ? '/online' : '/offline')</script>")
        if url.path == "/login":
            self.send_header("Set-Cookie", f"demo={self.server.uid}; Max-Age=3600; Path=/")
        self.send_header("Content-Type", "text/html")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
        if url.path in ("/login", "/status", "/typed", "/viewer", "/copied", "/injected",
                        "/online", "/offline"):
            self.server.events.put((url.path, self.headers.get("User-Agent"),
                                    self.headers.get("Proxy-Authorization"),
                                    self.headers.get("Cookie")))


@contextlib.contextmanager
def fixture(uid):
    with ThreadingHTTPServer(("127.0.0.1", 0), FixtureProxy) as server:
        server.uid, server.events = uid, queue.Queue()
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join()


@unittest.skipUnless(os.getenv("BROWSER_DOCKER_TEST_ROOT"), "requires isolated Linux Docker test node")
class DockerSmoke(unittest.TestCase):
    def test_proxy_link_online_and_no_default_route(self):
        with tempfile.TemporaryDirectory(dir=os.environ["BROWSER_DOCKER_TEST_ROOT"]) as root, \
                fixture("link") as server, contextlib.ExitStack() as cleanup:
            service = runtime.Runtime(root)
            cleanup.callback(service.stop, "isolated")
            proxy = dict(host="127.0.0.1", port=server.server_port)
            with service._locked("isolated") as desktop:
                desktop.enable_link.touch()
            ident = service.ensure({"id": "isolated"}, proxy)["instance_id"]
            with service._locked("isolated") as desktop:
                self.assertTrue(desktop.linked.is_file())
                other, state = desktop.component("bridge")
                self.assertEqual("running", state)
            for container in (ident, other):
                info = json.loads(subprocess.check_output(["docker", "inspect", container]))[0]
                self.assertEqual("none", info["HostConfig"]["NetworkMode"])
                self.assertFalse(info["NetworkSettings"]["Ports"])
                self.assertFalse(info["HostConfig"]["CapAdd"])
                # Route lookup only. No external packets even on an unsafe regression.
                for host in ("8.8.8.8", "169.254.169.254", "2001:db8::1"):
                    route = subprocess.run(["nsenter", "--net=" + info["NetworkSettings"]["SandboxKey"],
                                            "ip", "route", "get", host], capture_output=True)
                    self.assertNotEqual(0, route.returncode)
                    self.assertIn(b"unreachable", route.stderr.lower())
            subprocess.run(["docker", "exec", ident, "google-chrome-stable",
                            "--user-data-dir=/home/browser/data", "http://identity.test/network"],
                           check=True, timeout=20, stdout=subprocess.DEVNULL)
            self.assertEqual("/online", server.events.get(timeout=12)[0])
            service.stop("isolated")
            with service._locked("isolated") as desktop:
                self.assertEqual(("", "absent"), desktop.component("bridge"))
                self.assertFalse(desktop.linked.exists())

    def visit(self, instance, server, path):
        subprocess.run([
            "docker", "exec", instance, "google-chrome-stable",
            "--user-data-dir=/home/browser/data", "http://identity.test" + path,
        ], check=True, timeout=20, stdout=subprocess.DEVNULL)
        while True:
            requested, ua, creds, cookie = server.events.get(timeout=12)
            if requested == path:
                break
        self.assertEqual(server.expected_ua, ua)
        expected = base64.b64encode(f"{server.uid}:fixture".encode()).decode()
        self.assertEqual("Basic " + expected, creds)
        if path == "/status":
            self.assertEqual("demo=" + server.uid, cookie)
        elif path == "/login":
            self.assertIsNone(cookie)

    def test_rfb_roles_enforced_without_web_client(self):
        """Both clients send raw RFB, independent of noVNC's UI viewOnly option."""
        with tempfile.TemporaryDirectory(dir=os.environ["BROWSER_DOCKER_TEST_ROOT"]) as root, \
                fixture("keyboard") as server, contextlib.ExitStack() as cleanup:
            service = runtime.Runtime(root)
            cleanup.callback(service.stop, "keys")
            service.ensure({"id": "keys"}, dict(host="127.0.0.1", port=server.server_port))
            asyncio.run(self._exercise_input(service, server))

    async def _exercise_input(self, service, server):
        from features.browser_identities.gateway import authenticate_desktop

        async def connect(view_only):
            path, _, password = service.target("keys", view_only)
            reader, writer = await asyncio.open_unix_connection(path)
            await authenticate_desktop(reader, writer, password)
            writer.write(b"\x01")  # ClientInit: shared
            init = await reader.readexactly(24)
            await reader.readexactly(int.from_bytes(init[-4:], "big"))
            return writer

        def key(writer, code, down):
            writer.write(struct.pack("!BBHI", 4, down, 0, code))

        def press(writer, code, ctrl=False):
            if ctrl:
                key(writer, 0xFFE3, True)
            key(writer, code, True)
            key(writer, code, False)
            if ctrl:
                key(writer, 0xFFE3, False)

        async def navigate(writer, url=None):
            press(writer, ord("l"), ctrl=True)
            await asyncio.sleep(0.15)
            if url:
                for char in url:
                    press(writer, ord(char))
            else:
                press(writer, ord("v"), ctrl=True)
            await asyncio.sleep(0.2)
            press(writer, 0xFF0D)
            await writer.drain()

        async def clipboard(writer, url):
            writer.write(struct.pack("!B3xI", 6, len(url)) + url)
            await writer.drain()
            await asyncio.sleep(0.25)

        async def expect(path):
            received = await asyncio.to_thread(server.events.get, True, 5)
            self.assertEqual(path, received[0])

        async with asyncio.timeout(30):
            control = await connect(False)
            viewer = await connect(True)
            try:
                await asyncio.sleep(1.3)
                await navigate(control, "http://identity.test/typed")
                await expect("/typed")
                await navigate(viewer, "http://identity.test/viewer")
                await asyncio.sleep(0.6)
                self.assertTrue(server.events.empty(), "viewer keyboard input was accepted")
                await clipboard(control, b"http://identity.test/copied")
                await clipboard(viewer, b"http://identity.test/injected")
                await navigate(control)
                await expect("/copied")
                self.assertTrue(server.events.empty())
            finally:
                viewer.close()
                control.close()
                await asyncio.gather(viewer.wait_closed(), control.wait_closed())

    def test_two_desktops_restart_and_verified_exit(self):
        from features.browser_identities.store import Store

        with tempfile.TemporaryDirectory(dir=os.environ["BROWSER_DOCKER_TEST_ROOT"]) as root, \
                fixture("a") as a, fixture("b") as b, contextlib.ExitStack() as cleanup:
            store = Store(root)
            actor = {"id": "fixture"}
            service = runtime.Runtime(Path(root) / "profiles")
            profiles = {}
            for server in (a, b):
                uid = server.uid
                profile = store.dispatch(actor, "POST", "/profiles", {"name": uid, "country": "US"})["profile"]
                server.expected_ua = profile["ua"]
                pid = profile["id"]
                proxy = dict(host="127.0.0.1", port=server.server_port,
                             username=uid, password="fixture")
                cleanup.callback(service.stop, pid)
                started = service.ensure(profile, proxy)
                self.assertEqual("running", started["state"])
                ident = started["instance_id"]
                self.assertEqual(ident, runtime.Runtime(service.root).ensure(profile, proxy)["instance_id"])
                path, _, control = service.target(pid, False)
                self.assertNotEqual(control, service.target(pid, True)[2])
                with socket.socket(socket.AF_UNIX) as rfb:
                    rfb.settimeout(5)
                    rfb.connect(path)
                    self.assertEqual(b"RFB 003.008\n", rfb.recv(12))
                info = json.loads(subprocess.check_output(["docker", "inspect", ident]))[0]
                self.assertEqual("none", info["HostConfig"]["NetworkMode"])
                self.assertFalse(info["HostConfig"]["Privileged"])
                self.assertFalse(info["NetworkSettings"]["Ports"])
                self.visit(ident, server, "/login")
                profiles[uid] = (ident, pid, proxy)
            self.assertNotEqual(a.expected_ua, b.expected_ua)
            self.assertNotEqual(service.target(profiles["a"][1], True)[0], service.target(profiles["b"][1], True)[0])
            for server in (a, b):
                self.visit(profiles[server.uid][0], server, "/status")
            old, pid, proxy = profiles["a"]
            self.assertFalse(service.stop(pid)["running"])
            self.assertEqual(profiles["b"][0], service.inspect(profiles["b"][1])["instance_id"])
            profile = Store(root).dispatch(actor, "GET", "/profiles/" + pid)["profile"]
            self.assertEqual(a.expected_ua, profile["ua"])
            second = service.ensure(profile, proxy)["instance_id"]
            self.assertNotEqual(old, second)
            self.visit(second, a, "/status")
            self.visit(profiles["b"][0], b, "/status")


if __name__ == "__main__":
    unittest.main()
