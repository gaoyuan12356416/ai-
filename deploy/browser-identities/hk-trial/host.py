"""Run a private, detached R01 test on a host without a Docker daemon.

Use the exported Firefox filesystem, matching runc and resolved seccomp rules.
Only the Unix proxy socket is shared. The browser has a private network namespace.
The launcher supplies the existing relay configuration on stdin over SSH.
"""
import argparse
import fcntl
import json
import os
from pathlib import Path
import secrets
import select
import socket
import subprocess
import sys
import time

ROOT = Path("/opt/r01-hk/pilot-20261230")
ASSETS = ROOT / "assets"
RAM = Path("/dev/shm/ai-r01-hk-pilot")
RUNC = [str(ASSETS / "runc"), "--root", "/run/ai-r01-hk-pilot"]
HERE = Path(__file__).resolve().parent
UID = 10001


def private(folder, uid=0):
    folder.mkdir(mode=0o700, exist_ok=True)
    if folder.is_symlink() or folder.stat().st_mode & 0o077:
        raise RuntimeError("expected private staging directory")
    os.chown(str(folder), uid, uid)


def config_file(name, value):
    dest = RAM / name
    with dest.open("x") as stream:
        json.dump(value, stream)
    os.chmod(str(dest), 0o400)
    os.chown(str(dest), UID, UID)


def bind(source, to, readonly=True):
    options = ["rbind", "nosuid", "nodev"]
    if readonly:
        options.append("ro")
    return {"destination": to, "type": "bind", "source": str(source), "options": options}


def runtime_id(part):
    return "r01-hk-pilot-" + part


def status(part):
    res = subprocess.run(RUNC + ["state", runtime_id(part)], stdout=subprocess.PIPE,
                         stderr=subprocess.DEVNULL)
    if res.returncode:
        return "absent"
    state = json.loads(res.stdout)
    if Path(state["bundle"]).resolve() != (ROOT / part):
        raise RuntimeError("unexpected trial bundle")
    return state["status"]


def prepare(part, mode):
    desktop = part == "desktop"
    bundle = ROOT / part
    private(bundle)
    # A private export directory may not have the normal mode of a container root.
    # Keep the parent private, but let the unprivileged process traverse /config.
    fs = ASSETS / "root-hk"
    fs.chmod(0o755)
    for leaf in ("config", "desktop", "egress"):
        (fs / leaf).mkdir(exist_ok=True)
        (fs / leaf).chmod(0o755)
    conf = json.loads((ROOT / "probe/config.json").read_text())
    conf["root"] = {"path": str(ASSETS / "root-hk"), "readonly": True}
    conf["hostname"] = "r01-test-" + part
    conf["process"] = {
        "terminal": False, "noNewPrivileges": True, "cwd": "/opt/browser",
        "args": ["/usr/bin/python3", "/opt/browser/" + part + ".py"],
        "env": ["PATH=/usr/local/bin:/usr/bin:/bin", "HOME=/home/browser", "DISPLAY=:1",
                "LANG=C.UTF-8", "PYTHONUNBUFFERED=1", "PYTHONDONTWRITEBYTECODE=1"],
        "user": {"uid": UID, "gid": UID}, "capabilities": {},
        "rlimits": [{"type": "RLIMIT_NOFILE", "soft": 4096, "hard": 4096},
                    {"type": "RLIMIT_CORE", "soft": 0, "hard": 0}]}
    linux = conf["linux"]
    linux["seccomp"] = json.loads((ASSETS / "seccomp.json").read_text())
    assert linux["seccomp"]["defaultAction"] == "SCMP_ACT_ERRNO"
    linux["resources"].update({
        "cpu": {"shares": 256, "quota": 180000 if desktop else 40000, "period": 100000},
        "memory": {"limit": (1536 if desktop else 160) * 1024 * 1024},
        "pids": {"limit": 768 if desktop else 56}})
    if not desktop:
        # Only the fixed-destination connector needs the host network.
        linux["namespaces"] = [x for x in linux["namespaces"] if x["type"] != "network"]
    mounts = [m for m in conf["mounts"] if m["destination"] != "/sys/fs/cgroup"]
    for m in mounts:
        if m["destination"] == "/dev/shm":
            m["options"] = ["nodev", "nosuid", "noexec", "mode=1777", "size=256m"]
    mounts += [{"type": "tmpfs", "source": "tmpfs", "destination": "/tmp",
                "options": ["nosuid", "nodev", "mode=1777", "size=256m"]},
               bind(RAM / (part + ".json"), "/config/" + part + ".json"),
               bind(RAM / "egress", "/egress", desktop)]
    if desktop:
        mounts += [bind(RAM / "display", "/desktop", False),
                   bind(ROOT / (mode + "-home"), "/home/browser", False)]
        if mode == "bench":
            mounts.append(bind(ROOT / "probe.html", "/opt/browser/ready.html"))
    conf["mounts"] = mounts
    (bundle / "config.json").write_text(json.dumps(conf))
    logfile = RAM / (part + ".log")
    with logfile.open("wb") as log:
        cmd = RUNC + ["run", "-d", "--bundle", str(bundle), runtime_id(part)]
        subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=log, stderr=log, check=True)
    expected = RAM / ("display/ready" if desktop else "egress/proxy.sock")
    for i in range(150):
        if expected.exists() and status(part) == "running":
            return
        if i % 10 == 0 and status(part) != "running":
            break
        time.sleep(.18)
    raise RuntimeError(part + " startup failed")


def stop():
    for part in ("desktop", "relay"):
        if status(part) == "running":
            # desktop.py handles TERM. The asyncio connector handles SIGINT as PID 1.
            subprocess.check_call(RUNC + ["kill", runtime_id(part), "TERM" if part == "desktop" else "INT"])
            for i in range(120):
                if status(part) != "running":
                    break
                time.sleep(.15)
        if status(part) == "stopped":
            subprocess.check_call(RUNC + ["delete", runtime_id(part)])
        if status(part) != "absent":
            raise RuntimeError("trial still stopping")
    for leaf in ("desktop.json", "relay.json", "display/ready", "display/vnc.sock",
                 "egress/proxy.sock", "mode"):
        try:
            (RAM / leaf).unlink()
        except FileNotFoundError:
            pass


def start(mode):
    if any(status(part) == "running" for part in ("desktop", "relay")):
        raise RuntimeError("another trial is active")
    stop()
    relay = json.load(sys.stdin)
    if relay.get("protocol") not in ("http", "https") or not relay.get("host"):
        raise ValueError("expected R01 relay settings")
    private(RAM / "egress", UID)
    private(RAM / "display", UID)
    private(ROOT / (mode + "-home"), UID)
    if mode == "bench":
        page = ROOT / "probe.html"
        page.write_bytes((HERE.parent / "neko/probe.html").read_bytes())
        page.chmod(0o644)
    try:
        config_file("relay.json", relay)
        config_file("desktop.json", {"native_firefox": True, "private_link": False,
                                     "passwords": [secrets.token_urlsafe(6) for _ in range(2)]})
        prepare("relay", mode)
        (RAM / "relay.json").unlink()
        prepare("desktop", mode)
        (RAM / "mode").write_text(mode)
        print("ready", mode, flush=True)
    except BaseException:
        stop()
        raise


def stream():
    with socket.socket(socket.AF_UNIX) as sock:
        sock.connect(str(RAM / "display/vnc.sock"))
        while True:
            readable = select.select([0, sock], [], [])[0]
            if 0 in readable:
                data = os.read(0, 65536)
                if not data:
                    return
                sock.sendall(data)
            if sock in readable:
                data = sock.recv(65536)
                if not data:
                    return
                sys.stdout.buffer.write(data)
                sys.stdout.buffer.flush()


if __name__ == "__main__":
    os.umask(0o077)
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("action", choices=["start", "stop", "status", "stream"])
    cli.add_argument("mode", choices=["bench", "operator"], nargs="?", default="bench")
    args = cli.parse_args()
    private(RAM)
    with (RAM / "lock").open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if args.action == "stream":
            if (RAM / "mode").read_text() != args.mode:
                raise RuntimeError("different test mode")
            stream()
        elif args.action == "start":
            start(args.mode)
        elif args.action == "stop":
            if (RAM / "mode").exists() and (RAM / "mode").read_text() != args.mode:
                raise RuntimeError("different test mode")
            stop()
        else:
            print(status("relay"), status("desktop"),
                  (RAM / "mode").read_text() if (RAM / "mode").exists() else "-")
