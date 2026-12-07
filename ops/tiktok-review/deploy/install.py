"""Run from the exact GitHub release on the CPU host; never restart publishers."""
import datetime
import hashlib
import json
import os
import pwd
import secrets
import shutil
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from urllib.request import urlopen

from cryptography.fernet import Fernet

def run(*args):
    return subprocess.check_output(args, text=True).strip()

source = Path(__file__).resolve().parents[1]
version = source.name
if not version or len(version) != 40 or any(x not in "0123456789abcdef" for x in version):
    raise SystemExit("Run the installer from /opt/tiktok-review/releases/<full-commit>")
disk_uuid = run("findmnt", "-n", "-o", "UUID", "/mnt/data-disk")
if disk_uuid != "3e8ac4e8-7770-456d-9e89-2ec5dd405fa8":
    raise SystemExit("Expected data disk is not mounted")
if shutil.disk_usage("/mnt/data-disk").free < 1024 ** 3:
    raise SystemExit("Insufficient data disk space")
dependencies = Path("/opt/tiktok-review/dependencies")
if not (dependencies / "cryptography-49.0.0.dist-info").exists():
    subprocess.check_call([sys.executable, "-m", "pip", "install", "--disable-pip-version-check",
                           "--index-url", "https://pypi.org/simple", "--only-binary=:all:", "--no-deps",
                           "--target", str(dependencies), "-r", str(source / "requirements.txt")])
root = Path("/mnt/data-disk/tiktok-review")
state = root / "state"
state.mkdir(parents=True, exist_ok=True, mode=0o700)
private = root / "private"
private.mkdir(exist_ok=True, mode=0o700)
backup = root / "backups" / datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
backup.mkdir(parents=True, mode=0o700)
if (state / "review.sqlite3").exists():
    with sqlite3.connect(str(state / "review.sqlite3")) as active_db, sqlite3.connect(str(backup / "review.sqlite3")) as backup_db:
        active_db.backup(backup_db)
    (backup / "review.sqlite3").chmod(0o600)
try:
    user = pwd.getpwnam("tiktok-review")
except KeyError:
    subprocess.check_call(["useradd", "--system", "--no-create-home", "--shell", "/sbin/nologin", "tiktok-review"])
    user = pwd.getpwnam("tiktok-review")
os.chown(state, user.pw_uid, user.pw_gid)
os.chmod(state, 0o700)
env_file = Path("/etc/tiktok-review.env")
nginx_file = Path("/etc/nginx/default.d/tiktok-review.conf")
unit_file = Path("/etc/systemd/system/tiktok-review.service")
current = Path("/opt/tiktok-review/current")
previous = str(current.resolve()) if current.is_symlink() else None
before = {"version": version, "previous": previous, "backup": str(backup), "files": {}}
for file in (env_file, nginx_file, unit_file):
    before["files"][str(file)] = file.exists()
    if file.exists():
        shutil.copy2(file, backup / file.name)
(backup / "before.json").write_text(json.dumps(before, indent=2))
# Capture only PIDs; never dump service environments or production credentials.
services = ["drama-material-api.service", "tt-post-service.service", "tt-auto-post-service.service"]
before["production_pids"] = {x: run("systemctl", "show", x, "-p", "MainPID", "--value") for x in services}
(backup / "before.json").write_text(json.dumps(before, indent=2))
if not env_file.exists():
    password, salt = secrets.token_urlsafe(22), secrets.token_hex(16)
    hashed = salt + ":" + hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 310000).hex()
    settings = {"REVIEW_ORIGIN": "https://ai.yingliangads.com", "REVIEW_PORT": "8897", "REVIEW_DATA_DIR": "/run/tiktok-review-state",
                "REVIEW_USERNAME": "tiktok-reviewer", "REVIEW_PASSWORD_HASH": hashed,
                "REVIEW_ENCRYPTION_KEY": Fernet.generate_key().decode(), "REVIEW_VERSION": version,
                "TT_REVIEW_CLIENT_ID": "", "TT_REVIEW_CLIENT_SECRET": "", "TT_REVIEW_AUTHORIZATION_URL": ""}
    env_file.write_text("\n".join(k + "=" + v for k, v in settings.items()) + "\n")
    env_file.chmod(0o600)
    delivery = {"url": "https://ai.yingliangads.com/tiktok-review/", "login_url": "https://ai.yingliangads.com/tiktok-review/login",
                "username": "tiktok-reviewer", "password": password,
                "note": "Private reviewer credentials. Review-only session; no production access. Share only with TikTok's review team."}
    (private / "reviewer-access.json").write_text(json.dumps(delivery, indent=2))
    (private / "reviewer-access.json").chmod(0o600)
else:
    lines = [line for line in env_file.read_text().splitlines() if not line.startswith(("REVIEW_VERSION=", "REVIEW_DATA_DIR="))]
    env_file.write_text("\n".join(lines + ["REVIEW_VERSION=" + version, "REVIEW_DATA_DIR=/run/tiktok-review-state"]) + "\n")
unit_changed = not unit_file.exists() or unit_file.read_bytes() != (source / "deploy/tiktok-review.service").read_bytes()
nginx_changed = not nginx_file.exists() or nginx_file.read_bytes() != (source / "deploy/tiktok-review.conf").read_bytes()
if unit_changed: shutil.copy2(source / "deploy/tiktok-review.service", unit_file)
if nginx_changed: shutil.copy2(source / "deploy/tiktok-review.conf", nginx_file)
candidate = current.with_name("current.next")
if candidate.is_symlink():
    candidate.unlink()
candidate.symlink_to(source)
os.replace(candidate, current)
try:
    if nginx_changed: subprocess.check_call(["nginx", "-t"])
    if unit_changed: subprocess.check_call(["systemctl", "daemon-reload"])
    subprocess.check_call(["systemctl", "enable", "tiktok-review.service"])
    subprocess.check_call(["systemctl", "restart", "tiktok-review.service"])
    for attempt in range(10):
        try:
            with urlopen("http://127.0.0.1:8897/tiktok-review/health", timeout=2) as response:
                health = json.load(response)
            if health.get("version") == version:
                break
        except OSError:
            pass
        time.sleep(1)
    else:
        raise RuntimeError("Review service health did not confirm the deployed version")
    if nginx_changed: subprocess.check_call(["systemctl", "reload", "nginx"])
except Exception:
    for file in (nginx_file, unit_file):
        if before["files"][str(file)]: shutil.copy2(backup / file.name, file)
        elif file.exists(): file.unlink()
    if previous:
        candidate.symlink_to(previous)
        os.replace(candidate, current)
    else:
        subprocess.run(["systemctl", "stop", "tiktok-review.service"])
    subprocess.run(["systemctl", "daemon-reload"])
    raise
after = {x: run("systemctl", "show", x, "-p", "MainPID", "--value") for x in services}
before["production_pids_after"] = after
before["production_pids_unchanged"] = after == before["production_pids"]
(backup / "deployment.json").write_text(json.dumps(before, indent=2))
print(json.dumps(before, indent=2))
