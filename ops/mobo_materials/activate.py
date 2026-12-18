#!/usr/bin/env python3
"""Install the MoboBoost import release without resetting the library's state."""
import argparse
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import tempfile
import time
from urllib.request import ProxyHandler, build_opener


DISK = Path("/mnt/data-disk")
DATA = DISK / "moboreels-library/data"
CURRENT = Path("/opt/moboreels-library/current")
LIB = "moboreels-library.service"
UNIT = Path("/etc/systemd/system/moboreels-material-import.service")
SITES = (Path("/root/drama_material_service/static"), Path("/usr/share/nginx/html"))
PACKAGE = Path("features/moboreels_library")
MODULES = ("material_download", "material_intake", "material_jobs", "material_provider",
           "material_worker", "service")
SERVICE_SHA = "8df721930a9763ede98698af497a549baf91c9efc29a589b2b3092351a8bc1ad"
BASE = {
    "moboreels-library.css": "dd4333ba6cf91705a8b406d75d914bb29c7d0371a5f3661e92f7bae4b280778f",
    "moboreels-library.js": "bcb9cec6e952b7afb5635a98c9e9c10a53e414b7231793c1dd8ac385cc99d392",
    "moboreels-library.html": "7a181817171c2435ff9e300574995f44e678b91b852b0c38d5969fe5ed5752d6",
}


def check(ok, message):
    if not ok:
        raise RuntimeError(message)


def sha(path):
    check(path.is_file() and not path.is_symlink(), f"Expected regular file: {path}")
    return hashlib.sha256(path.read_bytes()).hexdigest()


def run(*args, timeout=60):
    return subprocess.check_output(args, text=True, timeout=timeout).strip()


def state(unit, field="ActiveState"):
    return run("systemctl", "show", "-p", field, "--value", unit)


def install(src, dest, expected):
    with tempfile.NamedTemporaryFile(dir=dest.parent, delete=False) as tmp:
        staged = Path(tmp.name)
    try:
        shutil.copyfile(src, staged)
        staged.chmod(0o644)
        check(sha(staged) == expected, f"Staged file mismatch: {dest}")
        os.replace(staged, dest)
    finally:
        staged.unlink(missing_ok=True)


def pending(file, query):
    db = DATA / file
    if not db.exists():
        return False
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True, timeout=3)) as conn:
        return conn.execute(query + " LIMIT 1").fetchone() is not None


def idle():
    units = ("moboreels-library-sync.service", "moboreels-report-sync.service")
    jobs = (("sync", "sync_run", "payload", "'queued','running'"),
            ("reports", "report_run", "payload", "'queued','running'"),
            ("promotions", "promotions", "record_json", "'creating'"),
            ("media-accounts/registrations", "registrations", "payload", "'queued','submitting'"))
    for _ in range(6):
        busy = [u for u in units if state(u) not in ("inactive", "failed")]
        for db, table, column, statuses in jobs:
            if pending(db + ".sqlite3", f"SELECT 1 FROM {table} WHERE json_extract({column},'$.status') IN ({statuses})"):
                busy.append(table)
        if not busy:
            return
        time.sleep(2)
    raise RuntimeError(f"Library busy, retry after completion: {busy}")


def worker_idle():
    path = "material-import/jobs.sqlite3"
    check(not pending(path, "SELECT 1 FROM runs WHERE status IN ('queued','listing','running')")
          and not pending(path, "SELECT 1 FROM items WHERE claim IS NOT NULL OR state IN ('queued','downloading')"),
          "Import in progress. Leave worker running and retry rollback after completion.")


def switch(target):
    tmp = CURRENT.with_name(f".material-link-{os.getpid()}")
    tmp.symlink_to(target)
    os.replace(tmp, CURRENT)
    run("systemctl", "restart", LIB)
    http = build_opener(ProxyHandler({}))
    for _ in range(30):
        try:
            with http.open("http://127.0.0.1:8864/health", timeout=2) as r:
                ok = json.load(r).get("ok")
            pid = state(LIB, "MainPID")
            if ok and Path("/proc", pid, "cwd").resolve() == target:
                return
        except (OSError, ValueError):
            pass
        time.sleep(0.5)
    raise RuntimeError(f"Library failed health check in {target}")


def baseline(old):
    check(CURRENT.is_symlink() and CURRENT.resolve() == old, "Library symlink changed")
    check(sha(old / PACKAGE / "service.py") == SERVICE_SHA, "Library service drift")
    check(not UNIT.exists() and not UNIT.is_symlink() and state(UNIT.name, "LoadState") == "not-found",
          "Import service already installed")
    for site in SITES:
        for name, expected in BASE.items():
            check(sha(site / name) == expected, f"Static drift: {site / name}")


def deploy(record, source, commit):
    old = CURRENT.resolve(strict=True)
    release = record / "release"
    check(not record.exists() or not any(record.iterdir()), "Use a new empty record directory")
    check(old not in record.parents and state(LIB) == "active", "Check current library and record path")
    baseline(old)
    files = [PACKAGE / (m + ".py") for m in MODULES]
    files += [Path("static") / name for name in BASE]
    files.append(Path("deploy") / UNIT.name)
    hashes = {rel.as_posix(): sha(source / rel) for rel in files}
    check(shutil.disk_usage(DISK).free > 64 * 1024**2, "Insufficient space on data disk")
    record.mkdir(parents=True, exist_ok=True, mode=0o700)
    shutil.copy2(__file__, record / "activate.py")
    shutil.copytree(old, release, symlinks=True, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    for rel in files:
        dest = release / rel
        check(release in dest.parent.resolve().parents, "Unsafe release target")
        if rel.parent == PACKAGE:
            check(rel.name == "service.py" or not dest.exists(), f"Module already present: {rel}")
            compile((source / rel).read_bytes(), str(rel), "exec")
        install(source / rel, dest, hashes[rel.as_posix()])
    for i, site in enumerate(SITES):
        backup = record / "backup" / str(i)
        backup.mkdir(parents=True)
        for name, expected in BASE.items():
            install(site / name, backup / name, expected)
    manifest = dict(previous=str(old), commit=commit, source=str(source), files=hashes)
    (record / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    print(f"Rollback: python3 {record}/activate.py rollback --record {record}", flush=True)
    idle()
    baseline(old)
    unit_file = Path("deploy") / UNIT.name
    install(release / unit_file, UNIT, hashes[unit_file.as_posix()])
    run("systemctl", "daemon-reload")
    switch(release)
    run("systemctl", "enable", "--now", UNIT.name)
    time.sleep(2)
    check(state(UNIT.name) == "active", "Worker startup failed")
    for name, expected in BASE.items():
        for site in SITES:
            check(sha(site / name) == expected, f"Static drift: {site / name}")
            install(release / "static" / name, site / name, hashes["static/" + name])
    print(f"Active: {release} {commit}")


def rollback(record):
    saved = json.loads((record / "manifest.json").read_text())
    old, release, hashes = Path(saved["previous"]), record / "release", saved["files"]
    check(CURRENT.is_symlink() and CURRENT.resolve() in (old, release), "Another release is active")
    check(sha(old / PACKAGE / "service.py") == SERVICE_SHA, "Previous library drift")
    if UNIT.exists() or UNIT.is_symlink():
        check(sha(UNIT) == hashes["deploy/" + UNIT.name], "Another worker unit installed")
    for i, site in enumerate(SITES):
        for name, expected in BASE.items():
            check(sha(record / "backup" / str(i) / name) == expected, "Invalid backup")
            check(sha(site / name) in (expected, hashes["static/" + name]), f"Static drift: {site / name}")
    worker_idle()
    if CURRENT.resolve() == release:
        idle()
        check(CURRENT.resolve() == release, "Concurrent library switch")
        switch(old)
    # The old API no longer accepts imports. A request started during the switch
    # may still be running. Do not stop its worker until it has finished.
    worker_idle()
    if UNIT.is_file():
        run("systemctl", "disable", "--now", UNIT.name)
        check(state(UNIT.name) in ("inactive", "failed"), "Worker still running")
        UNIT.unlink()
        run("systemctl", "daemon-reload")
    for name, expected in BASE.items():
        for i, site in enumerate(SITES):
            if sha(site / name) == hashes["static/" + name]:
                install(record / "backup" / str(i) / name, site / name, expected)
    print(f"Restored {old}. Business data and credentials retained.")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("deploy", "rollback"))
    parser.add_argument("--record", type=Path, required=True)
    parser.add_argument("--source", type=Path)
    parser.add_argument("--commit", default="")
    args = parser.parse_args()
    record = args.record.resolve()
    check(DISK in record.parents and os.access(DISK, os.W_OK)
          and run("findmnt", "-n", "-o", "UUID", DISK) == "3e8ac4e8-7770-456d-9e89-2ec5dd405fa8",
          "Record path must be on the mounted data disk")
    if args.action == "deploy":
        if not args.source:
            parser.error("deploy requires --source")
        deploy(record, args.source.resolve(strict=True), args.commit)
    else:
        rollback(record)


if __name__ == "__main__":
    main()
