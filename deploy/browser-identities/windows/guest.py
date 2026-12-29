"""Windows guest using a per-profile disk, without host networking or KVM."""
import json
import os
from pathlib import Path
import socket
import sys

QMP = "/tmp/r01-qmp.sock"


def args(install=False, display="none", bridge=False):
    if install and bridge:
        raise ValueError("Setup must run offline")
    network = "user,id=private,ipv6=off,restrict=on"
    if bridge:
        # The guest router is the isolated container's loopback. It has
        # only the per-desktop proxy listener and no host or external NIC.
        if set(os.listdir("/sys/class/net")) != {"lo"}:
            raise RuntimeError("Expected a loopback-only desktop namespace")
        network = "user,id=private,ipv6=off,host=10.0.2.100"
    cmd = ["qemu-system-x86_64", "-name", "Windows-Evaluation",
           "-machine", "q35,usb=on", "-accel", "tcg,thread=multi,tb-size=384",
           "-cpu", "max" if install else "Westmere", "-smp", "2,sockets=1,cores=2,threads=1", "-m", "4096",
           "-vga", "std", "-display", display, "-device", "usb-tablet",
           "-rtc", "base=utc,clock=host", "-monitor", "none", "-parallel", "none",
           "-qmp", f"unix:{QMP},server=on,wait=off",
           "-serial", "file:/vm/boot.log", "-netdev", network, "-device", "e1000e,netdev=private",
           "-drive", "if=ide,index=0,file=/vm/system.qcow2,format=qcow2,cache=writeback,discard=unmap"]
    if install:
        cmd += ["-boot", "order=c,once=d", "-drive",
                "if=ide,index=2,media=cdrom,file=/media/windows.iso,readonly=on,format=raw",
                "-drive", "if=ide,index=3,media=cdrom,file=/vm/firstboot.iso,readonly=on,format=raw"]
    else:
        cmd += ["-boot", "order=c"]
        if Path("/vm/firefox.iso").is_file():
            cmd += ["-drive", "if=ide,index=2,media=cdrom,file=/vm/firefox.iso,readonly=on,format=raw"]
    return cmd


def monitor(operation):
    requests = {"status": {"execute": "query-status"},
                "shutdown": {"execute": "system_powerdown"},
                "stats": {"execute": "query-blockstats"},
                "frame": {"execute": "screendump", "arguments": {"filename": "/tmp/frame.ppm"}}}
    with socket.socket(socket.AF_UNIX) as sock:
        sock.settimeout(10)
        sock.connect(QMP)
        with sock.makefile("rb") as stream:
            assert "QMP" in json.loads(stream.readline())
            for item in ({"execute": "qmp_capabilities"}, requests[operation]):
                sock.sendall(json.dumps(item).encode("ascii") + b"\n")
                while True:
                    reply = json.loads(stream.readline())
                    if "event" not in reply:
                        break
                if "error" in reply:
                    raise RuntimeError(reply["error"]["desc"])
            return reply["return"]


if __name__ == "__main__":
    command = sys.argv[1]
    if command == "install":
        if Path("/vm/installation.started").exists():
            raise SystemExit("Refusing a second automated installation")
        Path("/vm/installation.started").touch(exist_ok=False)
        os.execvp("qemu-system-x86_64", args(install=True))
    elif command == "stats":
        for drive in monitor("stats"):
            print(drive["device"], {k:drive["stats"][k] for k in ("rd_bytes", "wr_bytes")})
    else:
        print(monitor(command))
