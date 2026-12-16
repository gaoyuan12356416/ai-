"""Deploy the timeout message renderer on the CPU relay and retain its delivery ledger."""
import argparse
from contextlib import closing
import hashlib
import http.client
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import time


UNIT = "fb-page-v2-alerts.service"
DROP = Path("/etc/systemd/system/" + UNIT + ".d/zzzzzzzzzz-combined-recovery.conf")
LEDGER = Path("/mnt/data-disk/fb-page-assignment-v2/alerts/v2-incidents.sqlite3")
MODULE = Path("features/fb_page_assignment_v2/alerts.py")


def system(*args):
    return subprocess.check_output(["systemctl", *args], universal_newlines=True).strip()


def working_directory():
    return Path(system("show", "--value", "-p", "WorkingDirectory", UNIT)).resolve()


def activate(directory):
    system("daemon-reload")
    if working_directory() != directory:
        raise RuntimeError("another working directory override is effective")
    system("restart", UNIT)
    until = time.monotonic() + 15
    while time.monotonic() < until:
        client = http.client.HTTPConnection("127.0.0.1", 19844, timeout=2)
        try:
            client.request("GET", "/healthz")
            response = client.getresponse()
            pid = system("show", "--value", "-p", "MainPID", UNIT)
            if (response.status == 200 and json.loads(response.read()).get("ok")
                    and Path("/proc", pid, "cwd").resolve() == directory):
                return
        except (OSError, ValueError):
            pass
        finally:
            client.close()
        time.sleep(.25)
    raise RuntimeError("alert relay did not become healthy")


def override(folder):
    return "[Service]\nWorkingDirectory=" + str(folder / "alerts") + "\n"


def rollback(folder):
    previous = Path(json.loads((folder / "state.json").read_text())["previous"])
    if not DROP.exists() and working_directory() == previous:
        return
    if DROP.read_text() != override(folder):
        raise RuntimeError("a later alert configuration is active")
    DROP.unlink()
    activate(previous)


def install(source, folder, expected, expected_hash):
    previous = working_directory()
    if previous != expected or hashlib.sha256((previous / MODULE).read_bytes()).hexdigest() != expected_hash:
        raise RuntimeError("alert relay baseline changed")
    if DROP.exists():
        raise RuntimeError("alert relay override already exists")
    folder.mkdir(mode=0o700, parents=True)
    (folder / "unit.before").write_text(system("cat", UNIT))
    with closing(sqlite3.connect(LEDGER.as_uri() + "?mode=ro", uri=True)) as src:
        with closing(sqlite3.connect(str(folder / "alerts.before.sqlite3"))) as dst:
            src.backup(dst)
    shutil.copytree(previous, folder / "alerts", symlinks=True, ignore=shutil.ignore_patterns("__pycache__", ".git"))
    for name in ("alerts.py", "alerts_server.py", "publication_receipts.py"):
        module = MODULE.with_name(name)
        shutil.copy2(source / module, folder / "alerts" / module)
    shutil.copy2(Path(__file__), folder / "switch_alert_receipts.py")
    (folder / "state.json").write_text(json.dumps(dict(previous=str(previous), source=str(source))))
    with DROP.open("x") as out:
        out.write(override(folder))
    try:
        activate(folder / "alerts")
    except BaseException:
        rollback(folder)
        raise
    print(json.dumps(dict(working_directory=str(working_directory()), backup=str(folder), health=True)))


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("action", choices=["install", "rollback"])
    cli.add_argument("folder", type=Path)
    cli.add_argument("--source", type=Path)
    cli.add_argument("--expected", type=Path)
    cli.add_argument("--expected-hash")
    args = cli.parse_args()
    if args.action == "install":
        install(args.source.resolve(), args.folder.resolve(), args.expected.resolve(), args.expected_hash)
    else:
        rollback(args.folder.resolve())
