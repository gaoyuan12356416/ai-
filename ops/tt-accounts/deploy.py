"""Install an exact GitHub release, preserving concurrent production source.

This changes only the TT module, navigation, main API integration, and callback
routing. It uses the existing main API stop barrier and restores only its
dependent YouTube schedulers. Rollback never restores account DBs or credentials.
"""
import argparse
import hashlib
import importlib.util
import json
import os
import pwd
import re
import shutil
import socket
import sqlite3
import subprocess
import time
from pathlib import Path
from urllib.request import urlopen

from cryptography.fernet import Fernet
from integrate import TRANSFORMS

ROOT = Path("/mnt/data-disk/tt-accounts")
MAIN = Path("/root/drama_material_service")
PUBLIC = Path("/usr/share/nginx/html")
HEALTH = "/opt/publish-scheduler-health/current/scripts/publish_scheduler_health.py"
PRESERVED_UNITS = ["tt-post-service.service", "tt-auto-post-service.service", "x-post-automation.service", "tiktok-review.service"]


def run(args, **kwargs):
    return subprocess.run(args, check=True, capture_output=True, text=True, **kwargs).stdout


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def write(path, content, mode=0o644):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tt-accounts-stage")
    temporary.write_bytes(content if isinstance(content, bytes) else content.encode())
    temporary.chmod(mode)
    os.replace(temporary, path)


def mounted():
    uuid = run(["findmnt", "-n", "-o", "UUID", "/mnt/data-disk"]).strip()
    if uuid != "3e8ac4e8-7770-456d-9e89-2ec5dd405fa8" or shutil.disk_usage("/mnt/data-disk").free < 1024**3:
        raise RuntimeError("Verified writable data disk with 1 GiB free is required")


def snapshot_units():
    result = {}
    for name in ["drama-material-api.service", *PRESERVED_UNITS]:
        result[name] = run(["systemctl", "show", name, "-p", "MainPID", "-p", "ActiveState"]).strip()
    return result


def scheduler(action, backup):
    args = ["python3", HEALTH, action, "--lane", "youtube", "--output", str(backup / ("schedulers-" + action + ".json"))]
    if action == "restore":
        args += ["--baseline", str(backup / "schedulers-snapshot.json"), "--wait-seconds", "25"]
    result = subprocess.run(args, capture_output=True, text=True)
    write(backup / ("schedulers-" + action + ".log"), result.stdout + result.stderr, 0o600)
    if result.returncode:
        raise RuntimeError("Dependent scheduler check failed; inspect " + str(backup / ("schedulers-" + action + ".json")))


def wait_http(url, deadline=60):
    end = time.monotonic() + deadline
    while time.monotonic() < end:
        try:
            with urlopen(url, timeout=3) as response:
                return json.load(response)
        except Exception:
            time.sleep(1)
    raise RuntimeError("Health endpoint not ready: " + url)


def install(release):
    mounted()
    release = Path(release).resolve()
    version = release.name
    if not re.fullmatch(r"[a-f0-9]{40}", version) or release.parent != ROOT / "releases":
        raise ValueError("Use an exact verified GitHub SHA release under /mnt/data-disk/tt-accounts/releases")
    if not Path("/etc/systemd/system/tt-accounts.service").exists():
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 18981))
    backup = ROOT / "backups" / time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    backup.mkdir(parents=True, mode=0o700)
    manifest = {"version": version, "release": str(release), "files": [], "before_units": snapshot_units(), "stage": "preparing"}
    write(backup / "manifest.json", json.dumps(manifest, indent=2), 0o600)
    scheduler("snapshot", backup)
    # Transform current deployed files rather than copying the branch monolith.
    plans = {}
    for name, transform in TRANSFORMS.items():
        target = MAIN / name
        plans[str(target)] = (transform(target.read_text(encoding="utf-8")).encode(), target.stat().st_mode & 0o777)
    for name in ("quick-nav.js", "navigation.json"):
        target = PUBLIC / name
        plans[str(target)] = (TRANSFORMS["static/" + name](target.read_text(encoding="utf-8")).encode(), 0o644)
    for name in ("tt-accounts.html", "tt-accounts.js"):
        for root in (MAIN / "static", PUBLIC):
            plans[str(root / name)] = ((release / "static" / name).read_bytes(), 0o644)
    for source in (release / "features/tt_accounts").glob("*.py"):
        plans[str(MAIN / "features/tt_accounts" / source.name)] = (source.read_bytes(), 0o644)
    for source, target in (("tt-accounts.service", "/etc/systemd/system/tt-accounts.service"),
                           ("tt-accounts.conf", "/etc/nginx/default.d/tt-accounts.conf"),
                           ("tt-accounts-map.conf", "/etc/nginx/conf.d/tt-accounts-map.conf")):
        plans[target] = ((release / "ops/tt-accounts" / source).read_bytes(), 0o644)
    callback = Path("/etc/nginx/default.d/tiktok-review.conf")
    text = callback.read_text()
    prefix, sep, tail = text.partition("location = /tt-oauth/callback")
    if not sep:
        raise ValueError("Existing approved TikTok callback route is missing")
    if "$tt_accounts_callback_upstream" not in tail:
        if tail.count("proxy_pass http://127.0.0.1:8897;") != 2:
            raise ValueError("Unexpected existing callback configuration")
        tail = tail.replace("proxy_pass http://127.0.0.1:8897;", "proxy_pass http://$tt_accounts_callback_upstream$request_uri;")
    plans[str(callback)] = ((prefix + sep + tail).encode(), 0o644)
    # Compile without importing or starting any production workers.
    for path, (data, _) in plans.items():
        if path.endswith(".py"):
            compile(data.decode(), path, "exec")
    for index, (path, (data, mode)) in enumerate(plans.items()):
        target = Path(path)
        original = backup / ("file-" + str(index))
        item = {"path": path, "backup": str(original), "existed": target.exists(), "after_sha256": hashlib.sha256(data).hexdigest(), "mode": mode}
        if target.exists():
            shutil.copy2(target, original)
            item["before_sha256"] = sha(target)
            item["before_mode"] = target.stat().st_mode & 0o777
        manifest["files"].append(item)
    manifest["stage"] = "backed_up"
    write(backup / "manifest.json", json.dumps(manifest, indent=2), 0o600)
    print(json.dumps({"backup": str(backup), "stage": "backed_up"}), flush=True)
    try:
        pwd.getpwnam("tt-accounts")
    except KeyError:
        run(["useradd", "--system", "--home-dir", "/nonexistent", "--shell", "/sbin/nologin", "tt-accounts"])
    owner = pwd.getpwnam("tt-accounts")
    state = ROOT / "state"
    state.mkdir(exist_ok=True, mode=0o700)
    os.chown(state, owner.pw_uid, owner.pw_gid)
    # Preserve existing production grants and encryption keys on subsequent releases.
    env_path = Path("/etc/tt-accounts.env")
    if not env_path.exists():
        review = {}
        for line in Path("/etc/tiktok-review.env").read_text().splitlines():
            if line.strip() and not line.lstrip().startswith("#") and "=" in line:
                key, value = line.split("=", 1); review[key] = value.strip().strip('"').strip("'")
        if review.get("TT_REVIEW_CLIENT_ID") != "7715372359020085266":
            raise ValueError("Expected approved app configuration")
        values = {"TT_ACCOUNTS_" + suffix: review["TT_REVIEW_" + suffix] for suffix in ("CLIENT_ID", "CLIENT_SECRET", "AUTHORIZATION_URL", "REDIRECT_URI")}
        values.update(TT_ACCOUNTS_ENCRYPTION_KEY=Fernet.generate_key().decode(), TT_ACCOUNTS_INTERNAL_TOKEN=__import__("secrets").token_urlsafe(48),
                      TT_ACCOUNTS_DATA_DIR=str(state), TT_ACCOUNTS_VERSION=version)
        write(env_path, "".join(key + "=" + value + "\n" for key, value in values.items()), 0o600)
        write("/etc/tt-accounts-internal.token", values["TT_ACCOUNTS_INTERNAL_TOKEN"], 0o600)
    else:
        shutil.copy2(env_path, backup / "environment-before")
        env = env_path.read_text()
        env = re.sub(r"(?m)^TT_ACCOUNTS_VERSION=.*$", "TT_ACCOUNTS_VERSION=" + version, env)
        write(env_path, env, 0o600)
    if (state / "accounts.sqlite3").exists():
        with sqlite3.connect(str(state / "accounts.sqlite3")) as source, sqlite3.connect(str(backup / "accounts.sqlite3")) as target:
            source.backup(target)
    current = Path("/opt/tt-accounts/current")
    current.parent.mkdir(parents=True, exist_ok=True)
    manifest["previous_release"] = str(current.resolve()) if current.exists() else None
    # Catch concurrent source edits before replacing any integration files.
    for item in manifest["files"]:
        if item["existed"] and sha(item["path"]) != item["before_sha256"]:
            raise RuntimeError("Concurrent source edit detected: " + item["path"])
    for path, (data, mode) in plans.items():
        write(path, data, mode)
    temporary = current.with_name("current.next")
    temporary.symlink_to(release)
    os.replace(temporary, current)
    manifest["stage"] = "installed"
    write(backup / "manifest.json", json.dumps(manifest, indent=2), 0o600)
    run(["nginx", "-t"])
    run(["systemctl", "daemon-reload"])
    run(["systemctl", "enable", "tt-accounts.service"])
    run(["systemctl", "restart", "tt-accounts.service"])
    health = wait_http("http://127.0.0.1:18981/health")
    if health.get("version") != version:
        raise RuntimeError("Unexpected TT service version")
    # The installed ExecStop/ExecStartPost barrier drains only main-API work.
    print(json.dumps({"stage":"activating_main_api", "backup":str(backup)}), flush=True)
    run(["systemctl", "restart", "drama-material-api.service"])
    wait_http("http://127.0.0.1:8787/api/ui/topbar")
    scheduler("restore", backup)
    run(["systemctl", "reload", "nginx"])
    manifest["after_units"] = snapshot_units()
    for unit in PRESERVED_UNITS:
        if manifest["after_units"][unit] != manifest["before_units"][unit]:
            raise RuntimeError("Unrelated service changed during activation: " + unit)
    manifest["stage"] = "active"
    write(backup / "manifest.json", json.dumps(manifest, indent=2), 0o600)
    print(json.dumps({"ok": True, "version": version, "backup": str(backup), "service_health": health,
                      "unrelated_services_unchanged": True}), flush=True)


def rollback(backup):
    mounted()
    backup = Path(backup).resolve()
    if backup.parent != ROOT / "backups":
        raise ValueError("Invalid backup directory")
    manifest = json.loads((backup / "manifest.json").read_text())
    for item in manifest["files"]:
        if not Path(item["path"]).exists() or sha(item["path"]) != item["after_sha256"]:
            raise RuntimeError("Later source change must be reconciled before rollback: " + item["path"])
    # Snapshot fresh dependency state; do not re-enable anything deliberately paused later.
    recovery = backup / ("rollback-" + time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()))
    recovery.mkdir(mode=0o700)
    scheduler("snapshot", recovery)
    run(["systemctl", "stop", "tt-accounts.service"])
    for item in manifest["files"]:
        if item["existed"]:
            write(item["path"], Path(item["backup"]).read_bytes(), item["before_mode"])
        else:
            Path(item["path"]).unlink()
    previous = manifest.get("previous_release")
    if previous:
        current = Path("/opt/tt-accounts/current")
        current.unlink(); current.symlink_to(previous)
    run(["nginx", "-t"])
    run(["systemctl", "daemon-reload"])
    run(["systemctl", "restart", "drama-material-api.service"])
    scheduler("restore", recovery)
    if previous:
        run(["systemctl", "start", "tt-accounts.service"])
    run(["systemctl", "reload", "nginx"])
    print(json.dumps({"rolled_back": True, "credentials_and_account_db_preserved": True}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("install", "rollback"))
    parser.add_argument("path")
    args = parser.parse_args()
    install(args.path) if args.action == "install" else rollback(args.path)
