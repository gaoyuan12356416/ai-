"""Switch only the HK assignment API; finish accepted work and preserve receipts."""
import argparse
from contextlib import closing
from datetime import datetime, timezone, timedelta
import hashlib
import http.client
import json
import os
from pathlib import Path
import signal
import sqlite3
import subprocess
import time

ROOT = Path("/data/fb-page-assignment-v2")
POINTER = Path("/opt/fb-page-assignment-v2/current")
UNIT = "fb-page-v2.service"
PRIORITY = Path("/etc/systemd/system/" + UNIT + ".d/40-page-selection-priority.conf")
MEMORY = PRIORITY.with_name("60-catalog-memory.conf")
CPU_SHARES = b"[Service]\nCPUShares=2048\n"


def pid():
    return int(subprocess.check_output(["systemctl", "show", "--value", "-p", "MainPID", UNIT], text=True).strip())


def facts(db):
    return {r[0]: list(r[1:]) for r in db.execute(
        "SELECT task_id,external_id,fingerprint,pool,response FROM assignment")}


def db_open():
    return sqlite3.connect("file:" + str(ROOT / "state/assignment-v2.sqlite3") + "?mode=ro", uri=True)


def write(path, value):
    with path.open("x", encoding="utf-8") as f:
        json.dump(value, f, ensure_ascii=False)
        f.flush()
        os.fsync(f.fileno())


def health():
    client = http.client.HTTPConnection("10.89.0.125", 8944, timeout=2)
    try:
        client.request("GET", "/healthz")
        response = client.getresponse()
        return response.status == 200 and json.loads(response.read()) == {"ok": True, "version": 2}
    finally:
        client.close()


def activate(target):
    # Signal only the API owner. Its normal shutdown awaits clients, selectors,
    # receipt writes and background workers. Never force-stop an in-flight job.
    current_pid = pid()
    if current_pid:
        os.kill(current_pid, signal.SIGTERM)
        until = time.monotonic() + 60
        while pid() and time.monotonic() < until:
            time.sleep(0.5)
        if pid():
            raise RuntimeError("API still finishing accepted requests; pointer unchanged, no force kill")
    temp = POINTER.with_name(".selector-next-" + str(os.getpid()))
    temp.symlink_to(target)
    os.replace(temp, POINTER)
    subprocess.run(["systemctl", "start", UNIT], check=True, timeout=20)
    until = time.monotonic() + 60
    while time.monotonic() < until:
        try:
            if health() and pid() and Path("/proc", str(pid()), "cwd").resolve() == target:
                return
        except (OSError, ValueError):
            pass
        time.sleep(0.5)
    raise RuntimeError("new selector did not become healthy")


def remove_priority(owned):
    if owned and PRIORITY.exists():
        if PRIORITY.read_bytes() != CPU_SHARES:
            raise RuntimeError("a later CPU priority configuration is active")
        PRIORITY.unlink()
        subprocess.run(["systemctl", "daemon-reload"], check=True)


def remove_memory(owned, release):
    if owned and MEMORY.exists():
        if MEMORY.read_bytes() != (release / "ops/fb-page-v2" / MEMORY.name).read_bytes():
            raise RuntimeError("a later memory configuration is active")
        MEMORY.unlink()
        subprocess.run(["systemctl", "daemon-reload"], check=True)


def install(release, expected, priority=False, memory=False):
    release = Path(release).resolve()
    previous = POINTER.resolve()
    if release.parent != (ROOT / "releases").resolve() or previous.name != expected:
        raise ValueError("release path or deployed baseline changed")
    if not (release / "features/fb_page_assignment_v2/selection.py").is_file():
        raise ValueError("selector source missing")
    own_memory = memory and not MEMORY.exists()
    if memory:
        config = (release / "ops/fb-page-v2" / MEMORY.name).read_bytes()
        if not own_memory and MEMORY.read_bytes() != config:
            raise RuntimeError("selector memory configuration changed")
    own_priority = priority and not PRIORITY.exists()
    if priority and not own_priority and PRIORITY.read_bytes() != CPU_SHARES:
        raise RuntimeError("selector CPU priority file changed")
    stamp = datetime.now(timezone(timedelta(hours=8))).strftime("%Y%m%d-%H%M%S")
    backup = ROOT / "deployments" / ("direct-match-" + stamp + "-" + release.name[:8])
    backup.mkdir(mode=0o700)
    unit = subprocess.check_output(["systemctl", "cat", UNIT])
    (backup / "unit.before").write_bytes(unit)
    with closing(db_open()) as source, closing(sqlite3.connect(str(backup / "assignment.before.sqlite3"))) as dst:
        source.backup(dst)
        before = facts(dst)
    write(backup / "state.json", {"previous": str(previous), "candidate": str(release),
                                  "old_pid": pid(), "old_receipts": len(before), "own_priority": own_priority, "own_memory": own_memory,
                                  "unit_sha256": hashlib.sha256(unit).hexdigest()})
    (backup / "switch_selector.py").write_bytes(Path(__file__).read_bytes())
    try:
        if own_memory:
            MEMORY.parent.mkdir(parents=True, exist_ok=True)
            with MEMORY.open("xb") as file:
                file.write(config)
        if own_priority:
            PRIORITY.parent.mkdir(parents=True, exist_ok=True)
            with PRIORITY.open("xb") as file:
                file.write(CPU_SHARES)
        if own_priority or own_memory:
            subprocess.run(["systemctl", "daemon-reload"], check=True)
            unit = subprocess.check_output(["systemctl", "cat", UNIT])
        activate(release)
        with closing(db_open()) as db:
            after = facts(db)
        if any(after.get(k) != v for k, v in before.items()):
            raise RuntimeError("an original assignment receipt changed")
        if subprocess.check_output(["systemctl", "cat", UNIT]) != unit:
            raise RuntimeError("API unit configuration changed during activation")
        if priority:
            group = subprocess.check_output(["systemctl", "show", "--value", "-p", "ControlGroup", UNIT], text=True).strip()
            shares = Path("/sys/fs/cgroup/cpu,cpuacct") / group.lstrip("/") / "cpu.shares"
            if int(shares.read_text()) != 2048:
                raise RuntimeError("expected selector CPU shares did not take effect")
        result = {"release": release.name, "backup": str(backup), "pid": pid(),
                  "original_receipts_unchanged": len(before), "health": True}
        write(backup / "acceptance.json", result)
        print(json.dumps(result))
    except BaseException:
        remove_memory(own_memory, release)
        remove_priority(own_priority)
        if POINTER.resolve() == release:
            activate(previous)
        raise


def rollback(folder):
    folder = Path(folder).resolve()
    if folder.parent != (ROOT / "deployments").resolve():
        raise ValueError("invalid backup path")
    state = json.loads((folder / "state.json").read_text())
    current = POINTER.resolve()
    if str(current) == state["previous"]:
        print("previous release already selected")
        return
    if str(current) != state["candidate"]:
        raise RuntimeError("a later release is active")
    remove_memory(state.get("own_memory", False), current)
    remove_priority(state.get("own_priority", False))
    activate(Path(state["previous"]))
    print("rolled back selector code; all current receipts and catalog retained")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="action", required=True)
    start = sub.add_parser("install")
    start.add_argument("release")
    start.add_argument("--expected", required=True)
    start.add_argument("--cpu-priority", action="store_true", help="raise CPU shares for this cgroup v1 API")
    start.add_argument("--catalog-memory", action="store_true")
    back = sub.add_parser("rollback")
    back.add_argument("backup")
    args = p.parse_args()
    if args.action == "install":
        install(args.release, args.expected, args.cpu_priority, args.catalog_memory)
    else:
        rollback(args.backup)
