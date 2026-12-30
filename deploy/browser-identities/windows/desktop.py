"""Expose only the guest display, with the manager's separate input and viewer grants."""
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import time

from guest import args, monitor, QMP
from fit_display import GEOMETRY, fit

SOCKET = Path("/desktop/vnc.sock")
READY = SOCKET.with_name("ready")
stopping = False


def terminate(*_):
    global stopping
    stopping = True


def start(*command):
    # Only the supervisor receives Docker's stop signal. Power down the
    # guest via ACPI and wait for the disk to close before dropping X.
    return subprocess.Popen(command, stdin=subprocess.DEVNULL, start_new_session=True)


def main():
    os.umask(0o077)
    signal.signal(signal.SIGTERM, terminate)
    signal.signal(signal.SIGINT, terminate)
    os.environ.update(SDL_VIDEODRIVER="x11", SDL_AUDIODRIVER="dummy", XDG_RUNTIME_DIR="/tmp/run")
    Path("/tmp/run").mkdir(mode=0o700)
    config = json.loads(Path("/config/desktop.json").read_text())
    control, viewer = config["passwords"]
    encrypted = subprocess.run(["tigervncpasswd", "-f"], input=f"{control}\n{viewer}\n".encode(),
                               stdout=subprocess.PIPE, check=True).stdout
    if len(encrypted) != 16 or encrypted[:8] == encrypted[8:]:
        raise RuntimeError("Missing distinct desktop grants")
    Path("/tmp/vnc-auth").write_bytes(encrypted)
    display = start("Xtigervnc", ":1", "-geometry", GEOMETRY, "-depth", "24",
                    "-nolisten", "tcp", "-rfbport", "-1", "-rfbunixpath", str(SOCKET),
                    "-rfbunixmode", "0600", "-SecurityTypes", "VncAuth", "-rfbauth", "/tmp/vnc-auth",
                    "-AlwaysShared", "-SendCutText=0", "-MaxDisconnectionTime=0")
    vm = None
    proxy = None
    try:
        for _ in range(120):
            if stopping:
                return
            if display.poll() is not None:
                raise RuntimeError("Private display unavailable")
            if SOCKET.is_socket() and subprocess.call(["xdpyinfo"], stdout=subprocess.DEVNULL,
                                                     stderr=subprocess.DEVNULL) == 0:
                break
            time.sleep(.1)
        else:
            raise RuntimeError("Display startup timed out")
        command = args(display="sdl,gl=off,window-close=off", bridge=True)
        # Use the same bounded listener as Linux desktops. Libslirp's
        # per-connection command cannot close its inherited descriptors on
        # some workers. Keep Docker's security policy unchanged.
        proxy = start("socat", "TCP4-LISTEN:8118,bind=127.0.0.1,reuseaddr,fork",
                      "UNIX-CONNECT:/egress/proxy.sock")
        for _ in range(60):
            if proxy.poll() is not None:
                raise RuntimeError("Local proxy unavailable")
            try:
                with socket.create_connection(("127.0.0.1", 8118), timeout=.3):
                    break
            except OSError:
                time.sleep(.1)
        else:
            raise RuntimeError("Local proxy startup timed out")
        vm = start(*command, "-full-screen")
        pending = False
        while vm.poll() is None:
            if display.poll() is not None or proxy.poll() is not None:
                READY.unlink(missing_ok=True)
                terminate()
            if stopping and not pending:
                READY.unlink(missing_ok=True)
                try:
                    monitor("shutdown")
                    pending = True
                except (OSError, RuntimeError):
                    time.sleep(1)
            elif not stopping and not READY.exists() and Path(QMP).is_socket():
                tree = subprocess.run(["xwininfo", "-root", "-tree"], capture_output=True)
                if fit(tree.stdout):
                    READY.touch()
            time.sleep(.35)
        if vm.returncode:
            raise RuntimeError("Guest did not exit normally")
    finally:
        READY.unlink(missing_ok=True)
        if vm and vm.poll() is None:
            monitor("shutdown")
            vm.wait()
        if proxy and proxy.poll() is None:
            proxy.terminate()
            proxy.wait()
        if display.poll() is None:
            display.terminate()
            display.wait()


if __name__ == "__main__":
    main()
