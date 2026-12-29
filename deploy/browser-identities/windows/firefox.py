"""Build immutable browser media and change the two startup scripts on a *copy* of R01."""
from hashlib import sha256
import json
import os
from pathlib import Path
import struct
import subprocess
import tempfile

work = Path("/out")
os.umask(0o077)
original = Path("/base.qcow2")
src = Path(__file__).resolve().parent
disk = work / "system.qcow2"
media = work / "firefox.iso"
if disk.exists() or media.exists() or not original.is_file():
    raise SystemExit("Expected the read-only original and a new staging folder")


def run(*command):
    return subprocess.run(command, check=True)


def build_media():
    installer = Path("/firefox.exe")
    if sha256(installer.read_bytes()).hexdigest() != "7d63bd167a5bd61fb3a2b3ce2e49f56c6f56a1a28472bb4284d63bfbefa002c0":
        raise RuntimeError("Check this ESR installer against Mozilla SHA512SUMS")
    with tempfile.TemporaryDirectory(dir=work) as td:
        run("7z", "x", "-bso0", "-o" + td, installer, "core/*")
        root = Path(td) / "core"
        if not (root / "firefox.exe").is_file():
            raise RuntimeError("Firefox executable missing")
        proxy = dict(Mode="manual", HTTPProxy="10.0.2.100:8118", SSLProxy="10.0.2.100:8118", Locked=True)
        policy = dict(Proxy=proxy, DontCheckDefaultBrowser=True, OverrideFirstRunPage="",
                      DisableTelemetry=True, DisableFirefoxStudies=True, Preferences={
                          "browser.crashReports.unsubmittedCheck.autoSubmit2": dict(Value=False, Status="locked")})
        (root / "distribution").mkdir(exist_ok=True)
        (root / "distribution/policies.json").write_text(json.dumps({"policies": policy}))
        run("xorriso", "-as", "mkisofs", "-quiet", "-J", "-joliet-long", "-r",
            "-iso-level", "3", "-V", "R01FIREFOX", "-o", media, root)
        saved = subprocess.check_output(["7z", "x", "-so", "-tiso", media, "distribution/policies.json"])
        if json.loads(saved)["policies"] != policy:
            raise RuntimeError("Media policy mismatch")
        print("Firefox media verified", flush=True)


def prepare_disk():
    # This installation has a single MBR partition. Temporarily drop the
    # aligned prefix of the sparse temporary copy, without mounting guest files.
    with tempfile.TemporaryDirectory(dir=work) as td:
        scratch = Path(td) / "temporary.raw"
        cmd = Path(td) / "R01Start.cmd"
        cmd.write_text((src / "R01START.CMD").read_text(), newline="\r\n")
        run("qemu-img", "convert", "-f", "qcow2", "-O", "raw", "-m", "2", original, scratch)
        size = scratch.stat().st_size
        with scratch.open("rb") as f:
            mbr = f.read(512)
            start = struct.unpack_from("<I", mbr, 454)[0] * 512
            if (mbr[510:] != b"\x55\xaa" or mbr[450] != 7 or any(mbr[462:510])
                    or not 4096 <= start <= 16777216 or start % 4096):
                raise RuntimeError("Unexpected partition table")
            f.seek(0)
            prefix = f.read(start)
            if f.read(11)[3:] != b"NTFS    ":
                raise RuntimeError("Unexpected file system")
        run("fallocate", "--collapse-range", "-o", "0", "-l", str(start), scratch)
        for target in ("/ProgramData/R01/R01Start.cmd",
                       "/ProgramData/Microsoft/Windows/Start Menu/Programs/Startup/R01Start.cmd"):
            data = subprocess.check_output(["ntfscat", scratch, target])
            if b"chrome.exe" not in data or b"ProgramData/R01/ready.htm" not in data:
                raise RuntimeError("Unexpected startup script")
            run("ntfscp", scratch, cmd, target)
            if subprocess.check_output(["ntfscat", scratch, target]) != cmd.read_bytes():
                raise RuntimeError("Startup verification failed")
        run("fallocate", "--insert-range", "-o", "0", "-l", str(start), scratch)
        with scratch.open("r+b") as f:
            f.write(prefix)
        if scratch.stat().st_size != size:
            raise RuntimeError("Disk size changed")
        run("qemu-img", "convert", "-f", "raw", "-O", "qcow2", "-m", "2", scratch, disk)
        run("qemu-img", "check", "-f", "qcow2", disk)
        print("R01 Firefox startup and guest copy verified", flush=True)


build_media()
prepare_disk()
