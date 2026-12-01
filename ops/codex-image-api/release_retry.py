#!/usr/bin/env python3
"""Scoped, GitHub-staged rollout and two-phase rollback for generation rounds."""
import argparse
import datetime
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import time
from urllib.request import urlopen

from common import atomic_json

STATE = Path("/mnt/data-disk/codex-image-api")
CURRENT = Path("/opt/codex-image-api/current")
RELEASES = Path("/opt/codex-image-api/releases")
WORKER = "codex-image-worker.service"
API = "codex-image-api.service"
PIN = Path("/etc/systemd/system/codex-image-worker.service.d/90-image-retry-release.conf")


def command(*args):
    return subprocess.check_output(args, universal_newlines=True).strip()


def unit(service):
    return dict(line.split("=", 1) for line in command("systemctl", "show", service, "-p", "MainPID", "-p", "ActiveState", "-p", "SubState").splitlines() if "=" in line)


def running_from(service, module):
    values = unit(service)
    pid = int(values.get("MainPID", "0"))
    try:
        return values.get("ActiveState") == "active" and pid > 0 and Path("/proc/%d/cwd" % pid).resolve() == module.resolve()
    except OSError:
        return False


def check_disk():
    if command("findmnt", "-no", "UUID", "/mnt/data-disk") != "3e8ac4e8-7770-456d-9e89-2ec5dd405fa8":
        raise RuntimeError("expected data disk is not mounted")
    if shutil.disk_usage(STATE).free < 5 * 1024 ** 3:
        raise RuntimeError("insufficient data disk space")


def pin_worker(module):
    PIN.parent.mkdir(parents=True, exist_ok=True)
    data = "# Managed by codex-image-api release_retry.py\n[Service]\nWorkingDirectory=%s\nExecStart=\nExecStart=/usr/bin/python3 %s/worker.py\n" % (module, module)
    temporary = PIN.with_suffix(".next")
    temporary.write_text(data)
    os.chmod(temporary, 0o644)
    os.replace(temporary, PIN)
    command("systemctl", "daemon-reload")


def unpin_worker():
    if PIN.exists():
        if "Managed by codex-image-api release_retry.py" not in PIN.read_text():
            raise RuntimeError("worker override is owned by another change")
        PIN.unlink()
        command("systemctl", "daemon-reload")


def switch_link(release):
    temporary = CURRENT.with_name("retry-release.next")
    if temporary.is_symlink():
        temporary.unlink()
    temporary.symlink_to(release)
    os.replace(temporary, CURRENT)


def restart_worker_without_killing_jobs(module):
    pid = int(unit(WORKER).get("MainPID", "0"))
    if pid:
        # No systemd stop deadline: let the orchestrator finish its current I/O.
        # Its independent model units are never signalled.
        command("systemctl", "kill", "--kill-who=main", "--signal=SIGTERM", WORKER)
        deadline = time.monotonic() + 300
        while int(unit(WORKER).get("MainPID", "0")) == pid:
            if time.monotonic() >= deadline:
                raise RuntimeError("worker still finishing I/O; left intact with its pinned release")
            time.sleep(1)
    command("systemctl", "start", WORKER)
    deadline = time.monotonic() + 30
    while not running_from(WORKER, module):
        if time.monotonic() >= deadline:
            raise RuntimeError("worker did not start from the expected immutable release")
        time.sleep(1)


def ledger_snapshot(destination):
    source = sqlite3.connect("file:" + str(STATE / "state.sqlite3") + "?mode=ro", uri=True)
    target = sqlite3.connect(str(destination))
    try:
        source.backup(target)
    finally:
        target.close()
        source.close()


def active_images(retries_only=False):
    db = sqlite3.connect("file:" + str(STATE / "state.sqlite3") + "?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    try:
        condition = " AND generation>0" if retries_only else ""
        return [dict(row) for row in db.execute("SELECT task_id,ordinal,state,stage,attempt_id FROM images WHERE state IN ('queued','running')" + condition)]
    finally:
        db.close()


def api_health(module):
    if not running_from(API, module):
        raise RuntimeError("API is not running from the expected release")
    for attempt in range(15):
        try:
            with urlopen("http://127.0.0.1:18853/health", timeout=5) as response:
                if response.status == 200 and json.load(response).get("status") == "ok":
                    return
        except OSError:
            if attempt == 14:
                raise
        time.sleep(1)
    raise RuntimeError("API health check failed")


def deploy():
    check_disk()
    module = Path(__file__).resolve().parent
    release = module.parent.parent
    if len(release.name) != 40 or any(c not in "0123456789abcdef" for c in release.name):
        raise RuntimeError("stage this script under its exact GitHub commit release first")
    if PIN.exists():
        raise RuntimeError("a prior scoped rollout/rollback is unfinished; inspect its manifest and worker pin")
    previous = CURRENT.resolve()
    if previous == release:
        raise RuntimeError("release is already selected; inspect existing deployment receipt")
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    backup = STATE / "backups" / (stamp + "-manual-retry-" + release.name[:8])
    backup.mkdir(mode=0o700)
    ledger_snapshot(backup / "state-before.sqlite3")
    shutil.copytree(previous / "ops/codex-image-api", backup / "code-before", ignore=shutil.ignore_patterns("__pycache__"))
    if (STATE / "release.json").exists():
        shutil.copy2(STATE / "release.json", backup / "release-before.json")
    manifest_path = backup / "manifest.json"
    manifest = {"commit": release.name, "release": str(release), "previous_release": str(previous),
                "backup": str(backup), "scope": [WORKER, API], "inflight_before": active_images(), "phase": "backed_up"}
    atomic_json(manifest_path, manifest)
    # Pin and activate the compatible consumer before exposing the new producer.
    pin_worker(module)
    restart_worker_without_killing_jobs(module)
    manifest["phase"] = "worker_activated"
    atomic_json(manifest_path, manifest)
    switch_link(release)
    command("systemctl", "restart", API)
    api_health(module)
    unpin_worker()
    manifest.update(phase="activated", activated_at=time.time(), services_after={name: unit(name) for name in (WORKER, API)}, inflight_after=active_images())
    atomic_json(manifest_path, manifest)
    atomic_json(STATE / "release.json", {"commit": release.name, "backup": str(backup), "previous_release": str(previous), "scope": "image-api-and-worker", "activated_at": manifest["activated_at"]})
    print(json.dumps({"commit": release.name, "manifest": str(manifest_path), "phase": manifest["phase"], "rollback": "python3 %s rollback %s" % (Path(__file__).resolve(), manifest_path)}))


def rollback(manifest_path):
    check_disk()
    manifest_path = Path(manifest_path).resolve()
    if (STATE / "backups").resolve() not in manifest_path.parents:
        raise RuntimeError("manifest must be in this service's backup directory")
    manifest = json.loads(manifest_path.read_text())
    if manifest.get("phase") == "rolled_back":
        print(json.dumps({"phase": "rolled_back", "manifest": str(manifest_path)}))
        return
    release, previous = Path(manifest["release"]), Path(manifest["previous_release"])
    for candidate in (release, previous):
        if RELEASES.resolve() not in candidate.resolve().parents or not candidate.is_dir():
            raise RuntimeError("immutable release is missing or outside this feature")
    module = release / "ops/codex-image-api"
    old_module = previous / "ops/codex-image-api"
    pin_worker(module)
    if not running_from(WORKER, module):
        restart_worker_without_killing_jobs(module)
    if CURRENT.resolve() != previous.resolve() or not running_from(API, old_module):
        switch_link(previous)
        command("systemctl", "restart", API)
        api_health(old_module)
    pending = active_images(retries_only=True)
    manifest.update(phase="rollback_draining_retries", rollback_pending=pending)
    atomic_json(manifest_path, manifest)
    if pending:
        print(json.dumps({"phase": manifest["phase"], "pending_retry_images": len(pending), "next": "rerun the same rollback command after accepted retries finish; other images continue"}))
        return
    unpin_worker()
    restart_worker_without_killing_jobs(old_module)
    manifest.update(phase="rolled_back", rolled_back_at=time.time())
    atomic_json(manifest_path, manifest)
    atomic_json(STATE / "release.json", {"commit": previous.name, "rolled_back_from": release.name, "manifest": str(manifest_path), "activated_at": time.time()})
    print(json.dumps({"phase": "rolled_back", "commit": previous.name, "ledger_and_artifacts": "preserved"}))


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("deploy", "rollback"))
    parser.add_argument("manifest", nargs="?")
    args = parser.parse_args()
    if args.action == "deploy":
        deploy()
    elif args.manifest:
        rollback(args.manifest)
    else:
        parser.error("rollback requires a manifest")
