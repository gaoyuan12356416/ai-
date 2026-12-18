#!/usr/bin/env python3
"""Upgrade the initial MoboBoost importer. No stop/restart jobs or queue rewrites."""
import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import shutil
import signal
import sqlite3
import subprocess
import time
from urllib.request import build_opener, ProxyHandler

if __package__:
    from . import activate as base
else:
    import activate as base


BASE_COMMIT = "9395fc68071cc414b1771612adf2ff7350b81090"
WORKER = base.UNIT.name
MODULES = ("material_download", "material_jobs", "material_provider", "material_worker", "service", "material_ratio")
FILES = [f"{base.PACKAGE.as_posix()}/{m}.py" for m in MODULES] + ["static/" + n for n in base.BASE]
JOBS = "material-import/jobs.sqlite3"
LOCKS = {WORKER: "material-import/worker.lock", base.LIB: "service.lock"}
PROC = Path("/proc")


def manifest(release):
    return json.loads((release.parent / "manifest.json").read_text())


def verify(release, static_alternative=None):
    """The released tree and both live static copies must still belong to this deployment."""
    files = manifest(release)["files"]
    for rel, digest in files.items():
        base.check(base.sha(release / rel) == digest, f"Release drift: {rel}")
    for site in base.SITES:
        for name in base.BASE:
            key = "static/" + name
            base.check(base.sha(site / name) in (files[key], (static_alternative or {}).get(key)),
                       f"Static drift: {site / name}")


def stage(record, source, commit, old):
    baseline = manifest(old)
    base.check(baseline["commit"] == BASE_COMMIT and not (old / base.PACKAGE / "material_ratio.py").exists(),
               "Unexpected initial release")
    base.check(base.sha(base.UNIT) == baseline["files"]["deploy/" + WORKER], "Worker unit changed")
    verify(old)
    base.check(not record.exists() or not any(record.iterdir()), "Use an empty record directory")
    base.check(old not in record.parents and shutil.disk_usage(base.DISK).free > 64 * 1024**2,
               "Check the record path and data disk space")
    hashes = {name: base.sha(source / name) for name in FILES}
    record.mkdir(parents=True, exist_ok=True, mode=0o700)
    for script in (__file__, base.__file__):
        shutil.copy2(script, record / Path(script).name)
    release = record / "release"
    shutil.copytree(old, release, symlinks=True, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    for rel, digest in hashes.items():
        dest = release / rel
        base.check(release in dest.parent.resolve().parents, "Unsafe release target")
        if rel.endswith(".py"):
            compile((source / rel).read_bytes(), str(rel), "exec")
        base.install(source / rel, dest, digest)
    for i, site in enumerate(base.SITES):
        backup = record / "backup" / str(i)
        backup.mkdir(parents=True)
        for name in base.BASE:
            base.install(site / name, backup / name, baseline["files"]["static/" + name])
    saved = dict(previous=str(old), previous_commit=BASE_COMMIT, source=str(source), commit=commit,
                 files={**baseline["files"], **hashes})
    (record / "manifest.json").write_text(json.dumps(saved, indent=2) + "\n")
    print(f"Rollback: python3 {record}/upgrade.py rollback --record {record}", flush=True)
    return release


def check_ratio():
    """Old clients have no concept of ratio. Do not hand them a filtered run."""
    with closing(sqlite3.connect((base.DATA / JOBS).as_uri() + "?mode=ro", uri=True)) as db:
        if "ratio" in {r[1] for r in db.execute("PRAGMA table_info(runs)")}:
            busy = db.execute("SELECT 1 FROM runs WHERE status IN ('queued','listing','running') "
                              "AND ratio <> 'all' LIMIT 1").fetchone()
            base.check(not busy, "A filtered import is still active. Let this run finish before rollback.")


def safe_window():
    # A receipt without a claim remains on disk for readback. Only the active
    # write, transfer to COS or reconciliation needs to finish before TERM.
    query = ("SELECT 1 FROM items WHERE claim IS NOT NULL AND "
             "(state='checking' OR stage IN ('uploading','submitting','verifying'))")
    for _ in range(30):
        if not base.pending(JOBS, query):
            return
        time.sleep(1)
    raise RuntimeError("Active upload, submission or receipt check. Retry without stopping the worker.")


def snapshot(record, rollback):
    """An audit copy only. Never restore an old ledger over current receipts."""
    name = ("rollback" if rollback else "deploy") + f"-jobs-{time.time_ns()}.sqlite3"
    target = record / "backup" / name
    with closing(sqlite3.connect((base.DATA / JOBS).as_uri() + "?mode=ro", uri=True)) as source:
        with closing(sqlite3.connect(target)) as copy:
            source.backup(copy)
            base.check(copy.execute("PRAGMA quick_check").fetchone() == ("ok",), "Bad ledger snapshot")
            rows = copy.execute("SELECT id,received,total_bytes FROM items WHERE state='downloading'").fetchall()
    print("Ledger backup:", name, "resumable item bytes:", rows, flush=True)


def running(unit, release):
    pid = base.state(unit, "MainPID")
    return (pid.isdigit() and int(pid) > 1 and (PROC / pid / "cwd").resolve() == release
            and base.state(unit) == "active")


def term_handler(pid):
    status = (PROC / pid / "status").read_text().splitlines()
    mask = int(next(line.split()[1] for line in status if line.startswith("SigCgt:")), 16)
    return bool(mask & (1 << (signal.SIGTERM - 1)))


def handoff(unit, release, rollback):
    import fcntl
    if rollback and base.state(unit) in ("inactive", "failed") and base.state(unit, "MainPID") == "0":
        # Recovery after a candidate that failed to start. There is no process
        # to signal, but still require that its ownership lock is free.
        with (base.DATA / LOCKS[unit]).open("rb") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return
    base.check(running(unit, release) and base.state(unit, "Restart") == "on-failure",
               f"Unexpected process or restart policy: {unit}")
    pid = base.state(unit, "MainPID")
    if unit == WORKER:
        base.check(term_handler(pid), "Importer has no graceful TERM handler")
        safe_window()
    base.check(base.state(unit, "MainPID") == pid, "Main process changed before handoff")
    # Send only TERM to the known main process. No systemd stop timeout, no
    # signal to helper processes, no escalation. The importer joins its pool.
    os.kill(int(pid), signal.SIGTERM)
    print("Waiting for normal exit:", unit, pid, flush=True)
    while (PROC / pid).exists():
        time.sleep(0.25)
    for _ in range(60):
        if base.state(unit) == "inactive":
            break
        time.sleep(0.25)
    base.check(base.state(unit) == "inactive" and base.state(unit, "Result") == "success",
               f"Unclean exit: {unit}")
    with (base.DATA / LOCKS[unit]).open("rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)


def link(old, new):
    base.check(base.CURRENT.is_symlink() and base.CURRENT.resolve() == old, "Concurrent library switch")
    temp = base.CURRENT.with_name(f".mobo-upgrade-{os.getpid()}")
    temp.symlink_to(new)
    os.replace(temp, base.CURRENT)


def start(unit, release):
    base.run("systemctl", "start", unit)
    http = build_opener(ProxyHandler({}))
    for _ in range(60):
        if running(unit, release):
            if unit == WORKER:
                pid = base.state(unit, "MainPID")
                if term_handler(pid):
                    return
            else:
                try:
                    with http.open("http://127.0.0.1:8864/health", timeout=2) as response:
                        if json.load(response).get("ok"):
                            return
                except (OSError, ValueError):
                    pass
        time.sleep(0.25)
    raise RuntimeError(f"Startup not verified: {unit} in {release}")


def transition(record, current, target, rollback):
    previous, desired = manifest(current)["files"], manifest(target)["files"]
    verify(current, desired if rollback else None)
    subprocess.run(["/usr/bin/python3", "-B", "-c",
                    "from features.moboreels_library import service, material_worker"],
                   cwd=target, check=True, timeout=30)
    if rollback:
        check_ratio()
    base.idle()
    try:
        handoff(WORKER, current, rollback)
        # Keep the library online during the potentially slow file checkpoint.
        base.idle()
        if rollback:
            check_ratio()
        handoff(base.LIB, current, rollback)
        if rollback:
            check_ratio()  # no more producers can add a filtered job
        snapshot(record, rollback)
        link(current, target)
    except BaseException:
        if base.CURRENT.resolve() == current:
            for unit in (WORKER, base.LIB):
                if base.state(unit) == "inactive":
                    start(unit, current)
        raise
    try:
        start(WORKER, target)
    finally:
        start(base.LIB, target)
    for name in base.BASE:
        rel = "static/" + name
        for i, site in enumerate(base.SITES):
            src = record / "backup" / str(i) / name if rollback else target / rel
            digest = base.sha(site / name)
            if digest != desired[rel]:
                base.check(digest == previous[rel], f"Unexpected static change: {name}")
                base.install(src, site / name, desired[rel])
    verify(target)
    print("Active:", target, manifest(target)["commit"])


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("deploy", "rollback"))
    parser.add_argument("--source", type=Path)
    parser.add_argument("--record", type=Path, required=True)
    parser.add_argument("--commit", default="")
    args = parser.parse_args()
    record, current = args.record.resolve(), base.CURRENT.resolve(strict=True)
    base.check(base.DISK in record.parents and os.access(base.DISK, os.W_OK)
               and base.run("findmnt", "-n", "-o", "UUID", base.DISK) == "3e8ac4e8-7770-456d-9e89-2ec5dd405fa8",
               "Record path must be on the mounted data disk")
    if args.action == "deploy":
        if not args.source:
            parser.error("deploy requires --source")
        target = stage(record, args.source.resolve(strict=True), args.commit, current)
    else:
        base.check(current == record / "release", "A different release is active")
        target = Path(manifest(current)["previous"])
        base.check(manifest(target)["commit"] == BASE_COMMIT, "Unexpected rollback target")
        verify(target, manifest(current)["files"])
    transition(record, current, target, args.action == "rollback")


if __name__ == "__main__":
    main()
