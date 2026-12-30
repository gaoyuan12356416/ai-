"""Linux Docker node for private, persistent browser desktops.

Only the backend calls these methods, after authorizing the identity and resolving
the endpoint from the administrator's enrolled proxy inventory. A deterministic
container name + a host file lock serializes work even across manager restarts.
"""
import hashlib
import ipaddress
import json
import logging
import os
import re
import secrets
import stat
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path

try:
    import fcntl
except ImportError:  # Development and contract tests on Windows
    fcntl = None

LABEL = "com.yingliang.browser"
SECCOMP = Path(__file__).resolve().parent / "node" / "seccomp.json"
WINDOWS_RUNTIME = Path(__file__).resolve().parents[2] / "deploy" / "browser-identities" / "windows"
UID = 10001
LOG = logging.getLogger("browser-runtime")


def _private_link(browser, bridge):
    """One Ethernet pair per desktop. Neither end is attached to the host."""
    namespaces = []
    for instance in (browser, bridge):
        info = _docker("container", "inspect", "--format",
                       "{{.HostConfig.NetworkMode}} {{.NetworkSettings.SandboxKey}}", instance)
        match = re.fullmatch(r"none (/(?:var/)?run/docker/netns/[a-f0-9]{12})", info)
        if not match or os.path.samefile(match[1], "/proc/self/ns/net"):
            raise RuntimeError("无法确认隔离网络")
        namespaces.append(match[1])
    desktop, peer = namespaces
    if os.path.samefile(desktop, peer):
        raise RuntimeError("代理与浏览器共用了网络")

    def configure(namespace, commands):
        # All arguments are fixed or Docker-owned. No host routes, bridges,
        # NAT, DNS or NET_ADMIN capability inside either container.
        subprocess.run(["nsenter", "--net=" + namespace, "ip", "-batch", "-"],
                       input=commands, text=True, capture_output=True, check=True, timeout=4)

    configure(desktop, f"link add proxy0 type veth peer name desktop0 netns {peer}\n"
                       "address add 192.0.2.1/30 dev proxy0\nlink set proxy0 up\n")
    configure(peer, "address add 192.0.2.2/30 dev desktop0\nlink set desktop0 up\n")


def _docker(*args, missing=False, timeout=15):
    try:
        result = subprocess.run(
            ["docker", *args], capture_output=True, timeout=timeout,
            text=True, encoding="utf-8", errors="replace", check=False,
            env={**os.environ, "LC_ALL": "C"},
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise RuntimeError("Docker 未响应，请核实原实例状态") from error
    if result.returncode:
        if missing and any(s in result.stderr for s in ("No such container:", "No such object:")):
            return None
        # Do not include command lines, bind mount locations or raw Docker errors in API responses.
        raise RuntimeError("Docker 操作未成功，请检查节点和原实例状态")
    return result.stdout.strip()


def _proxy_config(proxy):
    try:
        host = ipaddress.ip_address(str(proxy["host"]))
        port = int(proxy["port"])
        protocol = str(proxy.get("protocol", "http")).lower()
        username = str(proxy.get("username") or "")
        password = str(proxy.get("password") or "")
        if (host.is_unspecified or host.is_multicast or host.is_link_local or "%" in str(host)
                or not 0 < port <= 65535 or protocol not in ("http", "https")
                or ":" in username or (password and not username)):
            raise ValueError
        if username and protocol == "http" and not host.is_private:
            raise RuntimeError("公网代理认证需要 HTTPS 或受保护的内网链路")
    except (KeyError, TypeError, ValueError):
        raise RuntimeError("代理配置无效，请检查节点地址和端口") from None
    return dict(host=str(host), port=port, protocol=protocol, username=username, password=password)


def firefox_marker(root, profile_id):
    digest = hashlib.sha256(str(profile_id).encode()).hexdigest()[:24]
    return Path(root) / digest / "native-firefox.image"


def _directory(path, owned=False):
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    if not stat.S_ISDIR(path.lstat().st_mode):
        raise RuntimeError("运行目录异常")
    path.chmod(0o700)
    if owned and hasattr(os, "chown"):
        os.chown(path, UID, UID)


def _write_secret(path, value):
    # Written only inside a service-owned tmpfs directory. The browser never
    # receives the proxy credentials, Docker socket, or another profile's files.
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o400)
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        json.dump(value, stream)
    if hasattr(os, "chown"):
        os.chown(path, UID, UID)


def _socket(path):
    try:
        return stat.S_ISSOCK(path.lstat().st_mode)
    except FileNotFoundError:
        return False


class Runtime:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.image = os.getenv("BROWSER_NODE_IMAGE", "ai-browser-node:local")
        if "," in str(self.root):
            raise ValueError("Docker bind root cannot contain a comma")
        self.namespace = hashlib.sha256(str(self.root).encode()).hexdigest()[:12]
        self.transient = Path("/dev/shm") / ("ai-browser-" + self.namespace)

    @contextmanager
    def _locked(self, profile_id):
        if profile_id is None or not str(profile_id).strip():
            raise ValueError("profile id is required")
        digest = hashlib.sha256(str(profile_id).encode()).hexdigest()[:24]
        work = self.root / digest
        _directory(work)
        with (work / "lock").open("a+b") as lock:
            if fcntl:
                fcntl.flock(lock, fcntl.LOCK_EX)
            yield _Desktop(
                "aib-" + self.namespace + "-" + digest, profile_id,
                work / "home", self.transient / digest,
            )

    def is_windows_pilot(self, profile_id):
        digest = hashlib.sha256(str(profile_id).encode()).hexdigest()[:24]
        return (self.root / digest / "windows-pilot.image").is_file() and not self.is_firefox_pilot(profile_id)

    def is_firefox_pilot(self, profile_id):
        return firefox_marker(self.root, profile_id).is_file()

    def inspect(self, profile_id):
        with self._locked(profile_id) as desktop:
            return desktop.status()

    def ensure(self, profile, proxy):
        config = _proxy_config(proxy)
        ua = str(profile.get("ua") or "")
        if any(c in ua for c in "\x00\r\n") or len(ua) > 1024:
            raise ValueError("无效的 UA")
        with self._locked(profile["id"]) as desktop:
            state = desktop.status()
            if state["running"]:
                return state
            if state["state"] == "starting":
                return desktop.wait()
            desktop.cleanup()
            image = _docker("image", "inspect", "--format", "{{.Id}}", self.image)
            if not image.startswith("sha256:"):
                raise RuntimeError("Chrome 节点镜像不可用")
            desktop.create(image, config, ua)
            return desktop.wait()

    def stop(self, profile_id):
        with self._locked(profile_id) as desktop:
            desktop.cleanup(stop=True)
            return desktop.status()

    def target(self, profile_id, view_only):
        """Return (Unix socket, 0, RFB password) exclusively to the trusted gateway."""
        with self._locked(profile_id) as desktop:
            if not desktop.status()["running"]:
                raise RuntimeError("此身份当前未运行")
            config = json.loads((desktop.tmp / "desktop.json").read_text())
            return str(desktop.vnc), 0, config["passwords"][1 if view_only else 0]


class _Desktop:
    def __init__(self, name, profile_id, home, tmp):
        self.name = name
        self.profile_id = profile_id
        self.home = home
        self.tmp = tmp
        self.vnc = tmp / "display" / "vnc.sock"
        self.ready = self.vnc.with_name("ready")
        self.linked = self.vnc.with_name("linked")
        # Operator-managed, outside the container's writable browser home.
        self.enable_link = self.home.parent / "proxy-link.enabled"
        self.windows = self.home.parent / "windows-pilot.image"
        self.firefox = self.home.parent / "native-firefox.image"
        self.proxy = tmp / "egress" / "proxy.sock"

    def component(self, part):
        name = f"{self.name}-{part}"
        raw = _docker("container", "inspect", "--format",
                      '{{.Id}} {{.State.Status}} {{index .Config.Labels "' + LABEL + '"}}',
                      name, missing=True)
        if raw is None:
            return "", "absent"
        fields = raw.split()
        if len(fields) != 3 or fields[2] != name or len(fields[0]) != 64:
            raise RuntimeError("容器归属无法确认，保留原实例")
        instance_id, state, _ = fields
        if state not in {"running", "exited"}:
            raise RuntimeError("容器状态待核实，保留原实例")
        return instance_id, state

    def status(self):
        instance_id, state = self.component("chrome")
        result = dict(profile_id=self.profile_id, instance_id=instance_id,
                      state="stopped", running=False)
        if state == "running":
            if self.component("relay")[1] != "running" or not _socket(self.proxy):
                raise RuntimeError("浏览器仍在运行，但代理转发服务不可用")
            if self.linked.is_file() and self.component("bridge")[1] != "running":
                raise RuntimeError("浏览器仍在运行，但隔离代理连接已断开")
            if _socket(self.vnc) and self.ready.is_file():
                result.update(state="running", running=True)
            else:
                result.update(state="starting")
        return result

    def wait(self):
        deadline = time.monotonic() + 28
        while time.monotonic() < deadline:
            if self.ready.is_file() and _socket(self.vnc):
                state = self.status()
                if state["running"]:
                    return state
            if self.component("chrome")[1] != "running":
                raise RuntimeError("浏览器启动失败，请核查容器日志")
            time.sleep(0.35)
        raise RuntimeError("浏览器启动未确认，请核查原实例")

    def cleanup(self, stop=False):
        for part in ("chrome", "bridge", "relay"):
            instance_id, state = self.component(part)
            if state == "running":
                if part == "chrome" and not stop:
                    raise RuntimeError("有活动实例，无法替换")
                # --time=-1 lets Chrome drain indefinitely, including if our
                # local CLI times out. Do not SIGKILL, release or retry blindly.
                limit = 100 if part == "chrome" and self.windows.is_file() else 35
                _docker("stop", "--time=-1", instance_id, timeout=limit)
                current_id, state = self.component(part)
                if current_id != instance_id or state != "exited":
                    raise RuntimeError("停止尚未确认")
            if state == "exited":
                _docker("rm", instance_id)
        for path in (self.ready, self.linked, self.vnc, self.proxy,
                     self.tmp / "desktop.json", self.tmp / "relay.json"):
            path.unlink(missing_ok=True)

    def _run(self, part, image, network, binds, flags, *command):
        name = f"{self.name}-{part}"
        mounts = []
        for source, target, readonly in binds:
            spec = f"type=bind,src={source},dst={target}"
            mounts += ["--mount", spec + (",readonly" if readonly else "")]
        return _docker("run", "-d", "--name", name, "--label", f"{LABEL}={name}",
                       "--network", network, "--user", f"{UID}:{UID}", "--init",
                       "--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
                       "--log-opt", "max-size=2m", "--log-opt", "max-file=2",
                       *flags, *mounts, image, *command, timeout=30)

    def _guest(self):
        if not self.windows.exists():
            return None
        image = self.windows.read_text().strip()
        folder = self.home.parent / "windows"
        disk = folder / "system.qcow2"
        media = folder / "firefox.iso"
        if (not re.fullmatch("sha256:[0-9a-f]{64}", image) or self.windows.is_symlink()
                or folder.is_symlink() or disk.is_symlink() or not disk.is_file()
                or media.is_symlink() or not media.is_file()
                or not (WINDOWS_RUNTIME / "desktop.py").is_file()):
            raise RuntimeError("Windows 测试节点配置不完整，保留现有资料")
        return image, folder

    def create(self, image, proxy, ua):
        # A root-owned opt-in takes priority over the preserved Windows marker.
        # Neither the VM disk nor the Chrome home is visible to Firefox.
        if self.firefox.is_symlink():
            raise RuntimeError("Firefox 镜像配置异常")
        native = self.firefox.exists()
        desktop_image, home = image, self.home
        if native:
            desktop_image = self.firefox.read_text().strip()
            if not re.fullmatch(r"sha256:[0-9a-f]{64}", desktop_image):
                raise RuntimeError("Firefox 镜像配置异常")
            home = self.home.parent / "firefox-home"
        guest = None if native else self._guest()
        _directory(home, owned=True)
        _directory(self.tmp.parent)
        _directory(self.tmp)
        _directory(self.proxy.parent, owned=True)
        _directory(self.vnc.parent, owned=True)
        control, viewer = secrets.token_urlsafe(6), secrets.token_urlsafe(6)
        while control == viewer:
            viewer = secrets.token_urlsafe(6)
        use_link = not guest and self.enable_link.is_file()
        _write_secret(self.tmp / "desktop.json", {"passwords": [control, viewer], "ua": "" if native else ua,
                                                  "private_link": use_link, "native_firefox": native})
        _write_secret(self.tmp / "relay.json", proxy)
        # The host-network relay listens on a single per-profile Unix socket,
        # not on TCP. Its only upstream is the enrolled proxy, never a website.
        self._run("relay", image, "host", [
            (self.proxy.parent, "/egress", False), (self.tmp / "relay.json", "/config/relay.json", True),
        ], ["--pids-limit", "32", "--memory", "96m"], "python3", "/opt/browser/relay.py")
        for _ in range(50):
            if _socket(self.proxy):
                break
            time.sleep(0.1)
        else:
            raise RuntimeError("代理转发服务未就绪")
        if guest:
            guest_image, folder = guest
            self._run("chrome", guest_image, "none", [
                (folder, "/vm", False), (self.vnc.parent, "/desktop", False),
                (self.proxy.parent, "/egress", True),
                (self.tmp / "desktop.json", "/config/desktop.json", True),
                (WINDOWS_RUNTIME, "/opt/pilot", True),
            ], [
                "--cpus", "2", "--cpu-shares", "128", "--memory", "5500m",
                "--memory-swap", "5500m", "--pids-limit", "384", "--shm-size", "128m",
                "--tmpfs", "/tmp:rw,nosuid,nodev,mode=1777,size=128m",
            ], "python3", "/opt/pilot/desktop.py")
            return
        binds = [
            (home, "/home/browser", False), (self.vnc.parent, "/desktop", False),
            (self.proxy.parent, "/egress", True),
            (self.tmp / "desktop.json", "/config/desktop.json", True),
        ]
        if use_link and not native:
            binds.append((SECCOMP.with_name("desktop.py"), "/opt/browser/desktop.py", True))
        desktop = self._run("chrome", desktop_image, "none", binds, [
            # Retain headroom for parallel tabs and the local fallback.
            "--security-opt", f"seccomp={SECCOMP}", "--pids-limit", "768",
            "--memory", os.getenv("BROWSER_NODE_MAX_MEMORY", "1536m"),
            "--shm-size", "256m", "--tmpfs", "/tmp:rw,nosuid,nodev,mode=1777,size=256m",
        ])
        if not use_link:
            return
        try:
            bridge = self._run("bridge", image, "none", [
                (self.proxy.parent, "/egress", True),
            ], ["--pids-limit", "512", "--memory", "128m"],
                "socat", "TCP4-LISTEN:8118,reuseaddr,fork", "UNIX-CONNECT:/egress/proxy.sock")
            _private_link(desktop, bridge)
        except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
            # desktop.py can still reach this identity's original Unix socket.
            LOG.warning("Private proxy link unavailable, retaining local proxy (%s)", type(exc).__name__)
