"""PID 1 child for a Chrome desktop with an isolated proxy-only network."""
import json
import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

SOCKET = Path("/desktop/vnc.sock")
READY = Path("/desktop/ready")
stopping = False


def shutdown(*_):
    global stopping
    stopping = True


def main():
    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    os.umask(0o077)
    os.environ["DBUS_SESSION_BUS_ADDRESS"] = "unix:path=/tmp/session-bus"
    os.environ["XDG_RUNTIME_DIR"] = "/tmp/runtime"
    Path("/tmp/runtime").mkdir(exist_ok=True)
    settings = json.loads(Path("/config/desktop.json").read_text())
    control, viewer = settings["passwords"]
    password = Path("/tmp/vncauth")
    password.write_bytes(subprocess.run(
        ["tigervncpasswd", "-f"], check=True,
        input=f"{control}\n{viewer}\n".encode("ascii"), stdout=subprocess.PIPE,
    ).stdout)
    if password.stat().st_size != 16:
        raise RuntimeError("VNC did not create two independent access roles")

    children = []
    chrome = None

    def start(*cmd):
        child = subprocess.Popen(cmd, stdin=subprocess.DEVNULL)
        children.append(child)
        return child

    def check():
        for child in children:
            if child.poll() is not None:
                raise RuntimeError(f"{child.args[0]} exited ({child.returncode})")

    try:
        start("dbus-daemon", "--session", "--nofork", "--nopidfile",
              "--address=" + os.environ["DBUS_SESSION_BUS_ADDRESS"])
        start("Xtigervnc", os.environ["DISPLAY"], "-geometry", "1440x900", "-depth", "24",
              "-nolisten", "tcp", "-rfbport", "-1", "-rfbunixpath", str(SOCKET),
              "-rfbunixmode", "0600", "-SecurityTypes", "VncAuth", "-rfbauth", str(password),
              "-AlwaysShared", "-SendCutText=0", "-MaxDisconnectionTime=0")
        # The manager joins two private network namespaces while X starts.
        # Chrome must see the link before it restores any existing tabs.
        proxy_host = "192.0.2.2"
        deadline = time.monotonic() + 8
        while settings.get("private_link") and time.monotonic() < deadline:
            check()
            if stopping:
                return
            try:
                with socket.create_connection((proxy_host, 8118), timeout=0.3):
                    pass
            except OSError:
                time.sleep(0.1)
                continue
            READY.with_name("linked").touch()
            break
        else:
            # Retain the same fixed Unix destination on older workers.
            if settings.get("private_link"):
                print("private proxy link unavailable, using loopback relay", file=sys.stderr)
            proxy_host = "127.0.0.1"
            start("socat", "TCP4-LISTEN:8118,bind=127.0.0.1,reuseaddr,fork",
                  "UNIX-CONNECT:/egress/proxy.sock")
        for _ in range(100):
            check()
            if stopping:
                return
            if SOCKET.is_socket() and not subprocess.call(
                    ["xdpyinfo"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL):
                break
            time.sleep(0.1)
        else:
            raise RuntimeError("display did not start")
        start("openbox", "--config-file", "/opt/browser/openbox.xml")
        command = [
            "google-chrome-stable", "--user-data-dir=/home/browser/data",
            f"--proxy-server=http://{proxy_host}:8118", "--proxy-bypass-list=<-loopback>",
            "--no-first-run", "--no-default-browser-check", "--disable-quic",
            "--window-size=1440,900", "--start-maximized", "--restore-last-session",
            "--disk-cache-size=52428800", "--disable-dev-shm-usage",
        ]
        if settings["ua"]:
            command.append("--user-agent=" + settings["ua"])
        chrome = start(*command)
        for _ in range(200):
            check()
            if stopping:
                return
            # Wait for a real mapped application window, not just an RFB listener.
            tree = subprocess.check_output(["xwininfo", "-root", "-tree"])
            if b"google-chrome" in tree.lower():
                READY.touch()
                break
            time.sleep(0.1)
        else:
            raise RuntimeError("Chrome did not create a window")
        while not stopping and chrome.poll() is None:
            check()
            time.sleep(0.4)
        if not stopping and chrome.returncode:
            raise RuntimeError("Chrome exited unexpectedly")
    finally:
        READY.unlink(missing_ok=True)
        if chrome and chrome.poll() is None:
            # Keep the X server and DBus alive until Chrome has flushed the profile.
            chrome.terminate()
            chrome.wait()
        for child in reversed(children):
            if child.poll() is None:
                child.terminate()


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"desktop startup or runtime failure: {type(exc).__name__}: {exc}", file=sys.stderr)
        sys.exit(1)
