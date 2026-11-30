"""Scoped directory update on top of the live composite TT release; no ledger rollback."""

import argparse
import fcntl
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import time
import urllib.request

import deploy

BASE = "4cd3baaceea8f92ba5335ebf9480e6d6b6a5cddf"
MODULES = ("features/tt_promotion/channels.py", "features/tt_promotion/http_server.py")
ASSETS = ("tt-promotion-channels.html", "tt-promotion-channels.js", "tt-promotion.css")
ROOT = Path("/mnt/data-disk/tt-channel-membership-20261130")
HEALTH = Path("/opt/publish-scheduler-health/current/scripts/publish_scheduler_health.py")


def git_data(revision, path):
    return subprocess.check_output(["git", "-C", str(deploy.SRC), "show", revision + ":" + path])


def stage(folder, commit):
    if (folder / "manifest.json").exists():
        raise RuntimeError("release already staged")
    previous = deploy.CURRENT.resolve(strict=True)
    records = []
    for rel in MODULES:
        if (previous / rel).read_bytes() != git_data(BASE, rel):
            raise RuntimeError("inspect concurrent module change: " + rel)
    for name in ASSETS:
        for root in (deploy.MAIN / "static", deploy.PUBLIC):
            target = root / name
            old, new = target.read_bytes(), (deploy.SRC / "static" / name).read_bytes()
            if old != git_data(BASE, "static/" + name):
                raise RuntimeError("inspect concurrent static change: " + str(target))
            index = len(records)
            deploy.atomic(folder / "before" / str(index), old)
            deploy.atomic(folder / "stage" / str(index), new)
            records.append(dict(target=str(target), index=index, before=deploy.sha(old), after=deploy.sha(new)))
    runtime = folder / "runtime"
    shutil.copytree(previous, runtime, symlinks=True, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    for rel in MODULES:
        deploy.atomic(runtime / rel, (deploy.SRC / rel).read_bytes())
    deploy.run("runuser", "-u", "tt-post", "--", "/usr/bin/python3", "-B", "-c",
               "from features.tt_promotion import channels,http_server", cwd=runtime)
    with sqlite3.connect((deploy.DATA / "promotion.sqlite3").as_uri() + "?mode=ro", uri=True) as source:
        with sqlite3.connect(folder / "before" / "promotion.sqlite3") as backup:
            source.backup(backup)
            if backup.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise RuntimeError("database backup integrity failed")
    record = dict(commit=commit, base=BASE, files=records,
                  link=dict(link=str(deploy.CURRENT), before=str(previous), after=str(runtime)),
                  modules={rel: deploy.blob(runtime / rel) for rel in MODULES})
    deploy.atomic(folder / "manifest.json", deploy.json_bytes(record), 0o600)
    print("staged", folder)


def wait_health():
    for _ in range(30):
        try:
            with urllib.request.urlopen("http://127.0.0.1:18920/health", timeout=2) as response:
                if response.status == 200 and json.load(response).get("ok"):
                    return
        except (OSError, ValueError):
            pass
        time.sleep(0.3)
    raise RuntimeError("TT channel API health failed")


def switch(folder, rollback=False):
    record = json.loads((folder / "manifest.json").read_text())
    if str(deploy.CURRENT.resolve()) not in (record["link"]["before"], record["link"]["after"]):
        raise RuntimeError("later runtime preserved")
    for entry in record["files"]:
        if deploy.blob(Path(entry["target"])) not in (entry["before"], entry["after"]):
            raise RuntimeError("later file preserved: " + entry["target"])
    for rel, expected in record["modules"].items():
        if deploy.blob(Path(record["link"]["after"]) / rel) != expected:
            raise RuntimeError("staged module changed: " + rel)
    tag = "rollback" if rollback else "activate"
    baseline = folder / (tag + "-schedulers-before.json")
    deploy.run("python3", HEALTH, "snapshot", "--lane", "tt", "--output", baseline)
    if not rollback:
        deploy.run("runuser", "-u", "tt-post", "--", "/usr/bin/python3", "-B", "-c",
                   "from features.tt_promotion.channels import initialize,promotion_db;initialize(promotion_db())",
                   cwd=record["link"]["after"])
    deploy.switch_link(record["link"], rollback)
    deploy.run("systemctl", "restart", "tt-promotion.service")
    wait_health()
    for entry in record["files"]:
        deploy.file_switch(entry, folder, rollback)
    deploy.run("python3", HEALTH, "restore", "--baseline", baseline, "--wait-seconds", "25",
               "--output", folder / (tag + "-schedulers-after.json"))
    deploy.atomic(folder / (tag + "-result.json"), deploy.json_bytes(dict(
        commit=record["commit"], runtime=str(deploy.CURRENT.resolve()), health="ok",
        restarted=["tt-promotion.service"], ledger_restored=False,
    )), 0o600)
    print(tag, record["commit"], "healthy; publishing ledgers and old services preserved")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("stage", "activate", "rollback"))
    parser.add_argument("commit")
    args = parser.parse_args()
    actual = subprocess.check_output(["git", "-C", str(deploy.SRC), "rev-parse", "HEAD"], text=True).strip()
    if actual != args.commit:
        raise RuntimeError("source commit mismatch")
    uuid = subprocess.check_output(["findmnt", "-n", "-o", "UUID", "--target", "/mnt/data-disk"], text=True).strip()
    if uuid != "3e8ac4e8-7770-456d-9e89-2ec5dd405fa8" or not Path("/mnt/data-disk").is_mount() or shutil.disk_usage("/mnt/data-disk").free < 256 * 1024**2:
        raise RuntimeError("mounted data disk with free space required")
    folder = ROOT / actual
    folder.mkdir(mode=0o755, parents=True, exist_ok=True)
    for child in ("before", "stage"):
        (folder / child).mkdir(mode=0o700, exist_ok=True)
    with open(deploy.DEPLOY / "promotion-update.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if args.action == "stage":
            stage(folder, actual)
        else:
            switch(folder, args.action == "rollback")


if __name__ == "__main__":
    main()
