"""Root-owned, private OCI desktops. All network connections leave via the
identity's Unix socket. The browser and its peer share no host interfaces.
"""
import asyncio
import hashlib
import json
import os
import secrets
import subprocess
import time
from pathlib import Path

from .runtime import Runtime, UID, _directory, _socket, _write_secret


def bind(source, target, write=False):
    return dict(type="bind", source=str(source), destination=target,
                options=["rbind", "nosuid", "nodev", "rw" if write else "ro"])


def link_namespaces(desktop, peer):
    """Use only the two new network namespaces, even if a process exits."""
    a, b = (f"/proc/{pid}/ns/net" for pid in (desktop, peer))
    if any(os.path.samefile(p, "/proc/self/ns/net") for p in (a, b)) or os.path.samefile(a, b):
        raise RuntimeError("expected separate isolated network namespaces")

    def net(ns, commands):
        subprocess.run(["nsenter", "--net=" + ns, "ip", "-batch", "-"],
                       input=commands, text=True, capture_output=True, check=True, timeout=5)
    net(a, f"link add proxy0 type veth peer name desktop0 netns {b}\n"
           "address add 192.0.2.1/30 dev proxy0\nlink set proxy0 up\n")
    net(b, "address add 192.0.2.2/30 dev desktop0\nlink set desktop0 up\n")


class OCIRuntime(Runtime):
    def __init__(self, root, assets):
        super().__init__(root)
        self.assets = Path(assets).resolve(strict=True)
        self.runc = [str(self.assets / "runc"), "--root", "/run/ai-browser-" + self.namespace]
        self.fs = self.assets / "rootfs"
        self.spec = (self.assets / "spec/config.json").read_text()
        self.filter = json.loads((self.assets / "seccomp.json").read_text())
        if self.filter.get("defaultAction") != "SCMP_ACT_ERRNO":
            raise ValueError("missing seccomp restrictions")
        self.listeners = {}
        _directory(self.transient)

    def healthy(self):
        return all((self.fs / p).is_file() for p in
                   ("opt/browser/tini", "opt/browser/desktop.py", "usr/bin/firefox-esr",
                    "opt/google/chrome/google-chrome")) and os.access(self.runc[0], os.X_OK)

    def tmp(self, pid):
        return self.transient / hashlib.sha256(pid.encode()).hexdigest()[:24]

    async def listen(self, pid, upstream):
        path = self.tmp(pid)
        _directory(path)
        _directory(path / "egress", True)
        sock = path / "egress/proxy.sock"
        if pid not in self.listeners:
            sock.unlink(missing_ok=True)
            self.listeners[pid] = await asyncio.start_unix_server(
                lambda reader, writer: upstream(pid, reader, writer), path=str(sock))
            os.chown(sock, UID, UID)
            sock.chmod(0o600)

    async def unlisten(self, pid):
        server = self.listeners.pop(pid, None)
        if server:
            server.close()
            await server.wait_closed()
            (self.tmp(pid) / "egress/proxy.sock").unlink(missing_ok=True)

    def _state(self, d, part):
        name = d.name + "-" + part
        result = subprocess.run(self.runc + ["state", name], capture_output=True, timeout=7)
        if result.returncode:
            if b"does not exist" in result.stderr or b"does not exist" in result.stdout:
                return "absent", 0
            raise RuntimeError("unknown container state")
        s = json.loads(result.stdout)
        if Path(s["bundle"]).resolve() != d.home.parent / part or s["id"] != name:
            raise RuntimeError("unexpected bundle")
        return s["status"], s["pid"]

    def _status(self, d):
        browser, _ = self._state(d, "browser")
        other, _ = self._state(d, "peer")
        state = "stopped"
        if browser in ("created", "creating", "running"):
            if other != "running" or browser != "running" or not d.ready.is_file() or not _socket(d.vnc):
                state = "starting"
            else:
                state = "running"
        return dict(profile_id=d.profile_id, instance_id=d.name if state != "stopped" else "",
                    state=state, running=(state == "running"))

    def inspect(self, profile_id):
        with self._locked(profile_id) as d:
            return self._status(d)

    def target(self, profile_id, view_only):
        with self._locked(profile_id) as d:
            if not self._status(d)["running"]:
                raise RuntimeError("desktop unavailable")
            settings = json.loads((d.tmp / "desktop.json").read_text())
            return str(d.vnc), 0, settings["passwords"][1 if view_only else 0]

    def _stop(self, d):
        for part in ("browser", "peer"):
            state, _ = self._state(d, part)
            name = d.name + "-" + part
            if state == "running":
                subprocess.run(self.runc + ["kill", name, "TERM"], timeout=7, check=True)
                deadline = time.monotonic() + 35
                while time.monotonic() < deadline:
                    state, _ = self._state(d, part)
                    if state != "running":
                        break
                    time.sleep(.2)
            if state == "stopped":
                subprocess.run(self.runc + ["delete", name], timeout=10, check=True)
            if self._state(d, part)[0] != "absent":
                raise RuntimeError("stop unconfirmed")
        for name in ("desktop.json", "display/ready", "display/linked", "display/vnc.sock"):
            (d.tmp / name).unlink(missing_ok=True)

    def stop(self, profile_id):
        with self._locked(profile_id) as d:
            self._stop(d)
            return self._status(d)

    def _create(self, d, part, home):
        desktop = part == "browser"
        bundle = d.home.parent / part
        _directory(bundle)
        cfg = json.loads(self.spec)
        cfg["root"] = dict(path=str(self.fs), readonly=True)
        cfg["hostname"] = "browser-" + part
        command = (["/usr/bin/python3", "/opt/browser/desktop.py"] if desktop else
                   ["/usr/bin/socat", "TCP4-LISTEN:8118,reuseaddr,fork", "UNIX-CONNECT:/egress/proxy.sock"])
        cfg["process"] = {
            "terminal": False, "noNewPrivileges": True, "cwd": "/opt/browser",
            "args": ["/opt/browser/tini", "--"] + command,
            "env": ["PATH=/usr/local/bin:/usr/bin:/bin", "HOME=/home/browser", "DISPLAY=:1",
                    "LANG=C.UTF-8", "PYTHONUNBUFFERED=1", "PYTHONDONTWRITEBYTECODE=1"],
            "user": {"uid": UID, "gid": UID}, "capabilities": {},
            "rlimits": [{"type": "RLIMIT_NOFILE", "soft": 4096, "hard": 4096},
                        {"type": "RLIMIT_CORE", "soft": 0, "hard": 0}]}
        linux = cfg["linux"]
        if not any(ns == {"type": "network"} for ns in linux["namespaces"]):
            raise RuntimeError("network namespace required")
        linux["seccomp"] = self.filter
        linux["resources"].update({
            "cpu": {"shares": 256, "quota": 180000 if desktop else 40000, "period": 100000},
            "memory": {"limit": (1536 if desktop else 128) * 1024 * 1024},
            "pids": {"limit": 768 if desktop else 512}})
        mounts = [m for m in cfg["mounts"] if m["destination"] != "/sys/fs/cgroup"]
        for m in mounts:
            if m["destination"] == "/dev/shm":
                m["options"] = ["nodev", "nosuid", "noexec", "mode=1777", "size=256m"]
        mounts += [dict(type="tmpfs", source="tmpfs", destination="/tmp",
                        options=["nosuid", "nodev", "mode=1777", "size=256m"])]
        if desktop:
            mounts += [bind(d.tmp / "desktop.json", "/config/desktop.json"),
                       bind(d.tmp / "display", "/desktop", True), bind(home, "/home/browser", True)]
        else:
            mounts.append(bind(d.tmp / "egress", "/egress"))
        cfg["mounts"] = mounts
        (bundle / "config.json").write_text(json.dumps(cfg))
        with (d.tmp / (part + ".log")).open("wb") as log:
            subprocess.run(self.runc + ["run", "-d", "--bundle", str(bundle), d.name + "-" + part],
                           stdin=subprocess.DEVNULL, stdout=log, stderr=log, timeout=18, check=True)
        return self._state(d, part)[1]

    def ensure(self, profile, proxy=None):
        ua = str(profile.get("ua") or "")
        if len(ua) > 1024 or any(c in ua for c in "\x00\r\n"):
            raise ValueError("invalid UA")
        with self._locked(profile["id"]) as d:
            current = self._status(d)
            if current["running"]:
                return current
            if current["state"] != "stopped":
                raise RuntimeError("existing desktop not ready")
            self._stop(d)
            if not _socket(d.tmp / "egress/proxy.sock"):
                raise RuntimeError("missing private relay")
            firefox = bool(profile.get("firefox"))
            home = d.home.parent / "firefox-home" if firefox else d.home
            _directory(home, True)
            _directory(d.tmp / "display", True)
            _write_secret(d.tmp / "desktop.json", dict(
                passwords=[secrets.token_urlsafe(6) for _ in range(2)],
                ua=ua, native_firefox=firefox, private_link=True))
            try:
                peer = self._create(d, "peer", home)
                browser = self._create(d, "browser", home)
                link_namespaces(browser, peer)
                for i in range(240):
                    if (d.tmp / "display/linked").is_file() and d.ready.is_file():
                        return self._status(d)
                    if i % 10 == 0 and self._state(d, "browser")[0] != "running":
                        break
                    time.sleep(.12)
                raise RuntimeError("desktop not ready")
            except Exception:
                self._stop(d)
                raise
