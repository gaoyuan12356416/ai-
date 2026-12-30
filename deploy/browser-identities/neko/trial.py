"""One isolated Firefox desktop with two display transports, for a short operator test.

Run as root on the browser host. The work directory must be private. Its test
profile lives in tmpfs. Never mount the original display, profile or settings.
The local operator reaches the test's RFB socket and signaling over SSH.
"""
import argparse
import json
import os
from pathlib import Path
import secrets
import select
import socket
import subprocess
import sys
import time
from ipaddress import IPv4Address

BASE = Path(__file__).resolve().parent
NEKO = "ghcr.io/m1k1o/neko/firefox@sha256:415730ef9e3c35d850fdbbb95aa150cb9eda0b9c260c61d1974fb3af39cb71c3"
TAG = "r01-display-trial"
LAB = TAG + "-firefox"
RTC = TAG + "-neko"
LABEL = "ai.display.trial"
TMP = "rw,nosuid,nodev,mode=1777,size=256m"


def docker(*args):
    return subprocess.check_output(["docker", *map(str, args)], text=True).strip()


def create(name, *args):
    docker("run", "--detach", "--init", "--read-only", "--name", name,
           "--label", LABEL + "=" + str(work), "--cap-drop", "ALL", "--security-opt",
           "no-new-privileges", "--no-healthcheck", "--tmpfs", "/tmp:" + TMP, *args)


def remove(name):
    if not docker("ps", "-aq", "--filter", "name=^/" + name + "$"):
        return
    if docker("inspect", "-f", '{{index .Config.Labels "ai.display.trial"}}', name) != str(work):
        raise RuntimeError("Unrelated container with that name")
    docker("stop", "-t", 15, name)
    docker("rm", name)


def desktop(image, egress):
    if not image.startswith("sha256:") or not (egress / "proxy.sock").is_socket():
        raise ValueError("Expect the native Firefox image and proxy directory")
    data = {"passwords": [secrets.token_urlsafe(6) for _ in range(2)], "ua": "",
            "native_firefox": True, "private_link": False}
    config = work / "desktop.json"
    with config.open("x") as f:
        json.dump(data, f)
    os.chown(config, 10001, 10001)
    display = work / "display"
    display.mkdir(exist_ok=True)
    os.chown(display, 10001, 10001)
    x = work / "x"
    x.mkdir(exist_ok=True)
    x.chmod(0o1777)
    # Archives unpacked with a private umask may leave the static page root-only.
    page = work / "probe.html"
    with page.open("xb") as f:
        f.write((BASE / "probe.html").read_bytes())
    page.chmod(0o644)
    seccomp = BASE.parents[2] / "features/browser_identities/node/seccomp.json"
    create(LAB, "--network", "none", "--ipc", "shareable", "--shm-size", "256m",
           "--user", "10001:10001", "--memory", "1536m", "--pids-limit", 768,
           "--security-opt", "seccomp=" + str(seccomp), "--tmpfs",
           "/home/browser:rw,uid=10001,gid=10001,mode=0700,size=384m",
           "-v", f"{config}:/config/desktop.json:ro", "-v", f"{display}:/desktop",
           "-v", f"{egress}:/egress:ro", "-v", f"{x}:/tmp/.X11-unix",
           "-v", f"{page}:/opt/browser/ready.html:ro", image)
    for _ in range(125):
        if (display / "ready").is_file() and (x / "X1").is_socket():
            return
        time.sleep(.2)
    raise RuntimeError("Test Firefox failed to start")


def media(address, port, fps, active, adaptive):
    if docker("inspect", "-f", '{{index .Config.Labels "ai.display.trial"}}', LAB) != str(work):
        raise RuntimeError("No trial desktop")
    remove(RTC)
    public = not address.is_loopback
    mode = "UDPMUX" if public else "TCPMUX"
    env = work / "rtc.env"
    env.write_text(f"""DISPLAY=:1
HOME=/tmp/home
XDG_RUNTIME_DIR=/tmp/run
NEKO_DESKTOP_DISPLAY=:1
NEKO_DESKTOP_SCREEN=1280x800@{fps}
NEKO_DESKTOP_INPUT_ENABLED=false
NEKO_SERVER_BIND=:8080
NEKO_MEMBER_MULTIUSER_USER_PASSWORD={secrets.token_urlsafe(20)}
NEKO_MEMBER_MULTIUSER_ADMIN_PASSWORD={secrets.token_urlsafe(24)}
NEKO_WEBRTC_ICELITE={str(not active).lower()}
NEKO_WEBRTC_NAT1TO1={address}
NEKO_WEBRTC_{mode}={port}
""")
    # The desktop refresh setting alone leaves Neko v3.2's VP8 encoder at 25 fps.
    # For the high-rate run retain the default bitrate and quantizer range.
    if fps == 60:
        pipeline = {
            "main": {"fps": "60", "gst_encoder": "vp8enc", "show_pointer": False,
                     "gst_params": {"target-bitrate": "round(3072 * 650)", "cpu-used": "4",
                                    "end-usage": "cbr", "threads": "4", "deadline": "1",
                                    "undershoot": "95", "buffer-size": "12288",
                                    "buffer-initial-size": "6144", "buffer-optimal-size": "9216",
                                    "keyframe-max-dist": "60", "min-quantizer": "4", "max-quantizer": "20"}}
        }
        # Optional motion test. Permit stronger quantization to limit bursts
        # on a congested link, at the cost of some image detail.
        if adaptive:
            pipeline["main"]["gst_params"].update({
                "target-bitrate": "900000", "max-quantizer": "56",
                "buffer-size": "500", "buffer-initial-size": "160",
                "buffer-optimal-size": "240", "cpu-used": "6",
            })
        with env.open("a") as stream:
            print("NEKO_CAPTURE_VIDEO_PIPELINES=" + json.dumps(pipeline), file=stream)
    publish = ["-p", f"{port}:{port}/udp"] if public else []
    create(RTC, "--entrypoint", "/bin/sh", "--user", "1000:1000", "--network", "bridge",
           "--ipc=container:" + LAB, "--pids-limit", 384, "--memory", "1024m",
           "--env-file", env, "-v", f"{work / 'x'}:/tmp/.X11-unix:ro", *publish,
           NEKO, "-ec", """
        mkdir -m 700 "$HOME" "$XDG_RUNTIME_DIR"
        pulseaudio --log-level=error --disallow-exit --exit-idle-time=-1 &
        for i in $(seq 1 60); do
            test ! -S /tmp/pulseaudio.socket || break
            sleep .1
        done
        exec /usr/bin/neko serve --server.static /var/www
    """)
    ip = docker("inspect", "-f", "{{.NetworkSettings.IPAddress}}", RTC)
    for _ in range(90):
        try:
            with socket.create_connection((ip, 8080), timeout=.4):
                print("Ready", ip, mode, port, fps)
                return
        except OSError:
            time.sleep(.2)
    raise RuntimeError("Test WebRTC startup failed")


def pipe():
    with socket.socket(socket.AF_UNIX) as conn:
        conn.connect(str(work / "display" / "vnc.sock"))
        while True:
            ready = select.select([0, conn], [], [])[0]
            if 0 in ready:
                msg = os.read(0, 65536)
                if not msg:
                    break
                conn.sendall(msg)
            if conn in ready:
                msg = conn.recv(65536)
                if not msg:
                    break
                sys.stdout.buffer.write(msg)
                sys.stdout.buffer.flush()


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("action", choices=["start", "media", "stop", "pipe"])
    cli.add_argument("work", type=Path)
    cli.add_argument("--image")
    cli.add_argument("--egress", type=Path)
    cli.add_argument("--ip", type=IPv4Address, default="127.0.0.1")
    cli.add_argument("--active", action="store_true", help="Let both peers perform ICE connectivity checks")
    cli.add_argument("--port", type=int, default=54872)
    cli.add_argument("--fps", type=int, choices=(30, 60), default=30)
    cli.add_argument("--adaptive", action="store_true", help="Limit VP8 bursts in the 60 fps trial")
    args = cli.parse_args()
    os.umask(0o077)
    work = args.work.resolve(strict=True)
    if work.stat().st_mode & 0o077 or work.stat().st_uid != 0:
        cli.error("Use a private, root-owned trial directory")
    if args.action == "start":
        desktop(args.image, args.egress.resolve(strict=True))
    if args.action in ("start", "media"):
        media(args.ip, args.port, args.fps, args.active, args.adaptive)
    if args.action == "pipe":
        pipe()
    if args.action == "stop":
        remove(RTC)
        remove(LAB)
        for leaf in ("desktop.json", "rtc.env", "probe.html", "display/ready", "display/vnc.sock", "x/X1"):
            (work / leaf).unlink(missing_ok=True)
