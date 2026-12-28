"""First install. Run from an exact GitHub archive. No business data in backups."""
import argparse
import fcntl
from hashlib import sha256
import http.client
import json
import os
from pathlib import Path
import pwd
import re
import shutil
import sqlite3
import stat
import subprocess
import tempfile
import time

from register import registry, navigation, MODULES

OPS = Path(__file__).resolve().parent
SRC = OPS.parents[1]
BASE = Path("/mnt/data-disk/editor-insights")
BACKUP = BASE / "deployments" / SRC.name
APP = Path("/root/drama_material_service")
ROOTS = (APP / "static", Path("/usr/share/nginx/html"))
UNIT = Path("/etc/systemd/system/editor-insights.service")
REFRESH = UNIT.with_name('editor-insights-refresh.service')
TIMER = UNIT.with_name('editor-insights-refresh.timer')
ARCHIVE = UNIT.with_name('editor-insights-archive.service')
UNITS = (UNIT,REFRESH,TIMER,ARCHIVE)
PROXY = Path("/etc/nginx/default.d/editor-insights.conf")
HEALTH = "/opt/publish-scheduler-health/current/scripts/publish_scheduler_health.py"
SERVICE = "drama-material-api.service"
DRAIN = "/opt/x-upload-continuity/current/scripts/pipeline_service_drain.py"
ACCOUNT = "editor-insights"
ASSETS = ["editor-insights." + ext for ext in ("html", "css", "js")]


def check(ok, reason):
    if not ok:
        raise RuntimeError(str(reason))


def run(*args):
    subprocess.run(args, check=True)


def output(*args):
    return subprocess.check_output(args, text=True).strip()


def hash_of(data):
    return sha256(data).hexdigest() if data is not None else None


def read(path):
    return path.read_bytes() if path.exists() else None


def replace(path, data, baseline):
    check(not path.is_symlink() and hash_of(read(path)) == baseline, "File changed: " + str(path))
    if data is None:
        path.unlink()
        return
    fd, name = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            if path.exists():
                saved = path.stat()
                os.fchown(fd, saved.st_uid, saved.st_gid)
                os.fchmod(fd, stat.S_IMODE(saved.st_mode))
            else:
                os.fchmod(fd, 0o644)
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def plan():
    items = {}
    for path, transform in [(APP / "app.py", registry)] + [(r / "navigation.json", navigation) for r in ROOTS]:
        old = path.read_bytes()
        items[path] = (old, transform(old))
    for r in ROOTS:
        for name in ASSETS:
            items[r / name] = (None, (SRC / "static" / name).read_bytes())
    for unit in UNITS:
        items[unit] = (None, (OPS / unit.name).read_bytes().replace(b"@SOURCE@", os.fsencode(SRC)))
    items[PROXY] = (None, (OPS / PROXY.name).read_bytes())
    for path, (before, after) in items.items():
        check(not path.is_symlink() and read(path) == before and after, path)
    return items


def get_json(port, path):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=6)
    try:
        conn.request("GET", path)
        response = conn.getresponse()
        check(response.status == 200, path)
        return json.loads(response.read())
    finally:
        conn.close()


def main_ready():
    # Standalone job workers are unaffected. Only in-process screenshot/composition jobs
    # must finish. X uploads use the installed ExecStop claim drain, not a PID kill.
    pid = output("systemctl", "show", SERVICE, "-p", "MainPID", "--value")
    check(pid != "0", "main API unavailable")
    tables = ["drama_screenshot_job"]
    if b"DRAMA_JOB_USE_WORKER=1" not in Path("/proc", pid, "environ").read_bytes().split(b"\0"):
        tables.append("drama_material_job")
    c = sqlite3.connect("file:" + str(APP / "data/drama_material_jobs.sqlite3") + "?mode=ro", uri=True)
    try:
        for table in tables:
            count = c.execute("SELECT count(*) FROM " + table + " WHERE status NOT IN ('done','failed')").fetchone()[0]
            if count:
                print("waiting for local jobs", table, count, flush=True)
                return False
    finally:
        c.close()
    check("pipeline_service_drain.py" in output("systemctl", "show", SERVICE, "-p", "ExecStop"), "drain unavailable")
    return True


def activate(install):
    audit = Path(tempfile.mkdtemp(prefix="activate-", dir=BACKUP))
    run("python3", "-B", HEALTH, "run", "--lane", "youtube", "--audit-dir", audit,
        "--", "systemctl", "restart", SERVICE)
    run("systemctl", "is-active", SERVICE)
    for i in range(100):
        try:
            modules = get_json(8787, "/api/ui/topbar")["modules"]
            break
        except (OSError, http.client.HTTPException, RuntimeError):
            if i==99:
                raise
            time.sleep(.5)
    for key, title, *_ in MODULES:
        check((modules.get(key) == title) if install else (key not in modules), "module " + key)
    state = json.loads(output("python3", "-B", DRAIN, "status", "--unit=" + SERVICE))
    check(state["held"] is False, "drain not released")
    print("main API registry applied; scoped scheduler audit:", audit, flush=True)


def save(items):
    BACKUP.mkdir(mode=0o700, parents=True, exist_ok=False)
    manifest = []
    for n, (path, (before, after)) in enumerate(items.items()):
        if before is not None:
            (BACKUP / str(n)).write_bytes(before)
        manifest.append(dict(path=str(path), before=hash_of(before), after=hash_of(after)))
    (BACKUP / "manifest.json").write_text(json.dumps(manifest, indent=2))
    return manifest


def account():
    try:
        pwd.getpwnam(ACCOUNT)
    except KeyError:
        run("useradd", "--system", "--user-group", "--no-create-home", "--shell", "/sbin/nologin", ACCOUNT)
    run("install", "-d", "-m", "2750", "-o", "root", "-g", ACCOUNT, BASE / "data")
    run("install", "-d", "-m", "0700", "-o", ACCOUNT, "-g", ACCOUNT, BASE / "state")
    if (BASE / "state/teams.db").exists():
        run("chown", ACCOUNT+":"+ACCOUNT, BASE / "state/teams.db")


def install():
    items = plan()
    while not main_ready():
        time.sleep(5)
    account()
    check((BASE/'data/current.json').exists(),'first complete snapshot required')
    manifest = save(items)
    # Activate the isolated service before adding public routes or menu entries.
    try:
        for unit in UNITS:
            replace(unit,items[unit][1],None)
        run("systemctl", "daemon-reload")
        run("systemctl", "enable", "--now", UNIT.name)
        for _ in range(40):
            try:
                if get_json(19143, "/health").get("ready") is True:
                    break
            except (OSError, http.client.HTTPException):
                time.sleep(.25)
        else:
            raise RuntimeError("Editor insights service did not start")
        for path, (before, after) in items.items():
            if path not in (APP / "app.py", *UNITS) and path.name != "navigation.json":
                replace(path, after, hash_of(before))
        run("nginx", "-t", "-q")
        run("systemctl", "reload", "nginx")
        while not main_ready():
            time.sleep(5)
        path = APP / "app.py"
        replace(path, items[path][1], hash_of(items[path][0]))
        activate(True)
        for root in ROOTS:
            path = root / "navigation.json"
            replace(path, items[path][1], hash_of(items[path][0]))
        run("systemctl","enable","--now",TIMER.name)
        run("systemctl","enable",ARCHIVE.name)
        run("systemctl","start","--no-block",ARCHIVE.name)
        verify(manifest)
        (BACKUP / "installed").touch()
    except Exception:
        print("activation interrupted; inspect manifest and use rollback", flush=True)
        raise


def verify(manifest):
    for entry in manifest:
        path = Path(entry["path"])
        check(hash_of(read(path)) == entry["after"], path)
    check(get_json(19143, "/health")["ready"], "not ready")
    check(all(k in get_json(8787, "/api/ui/topbar")["modules"] for k, *_ in MODULES), "registry")
    run("systemctl", "is-active", "nginx", SERVICE, UNIT.name,TIMER.name)
    print("Editor insights installed", SRC.name, "backup", BACKUP)


def rollback():
    manifest = json.loads((BACKUP / "manifest.json").read_text())
    changes = {}
    for n, entry in enumerate(manifest):
        path = Path(entry["path"])
        check(not path.is_symlink(), path)
        digest = hash_of(read(path))
        if digest == entry["before"]:
            continue
        check(digest == entry["after"], "Concurrent update: " + str(path))
        before = (BACKUP / str(n)).read_bytes() if entry["before"] is not None else None
        check(hash_of(before) == entry["before"], path)
        changes[path] = (before, digest)
    if APP / "app.py" in changes:
        while not main_ready():
            time.sleep(5)
    if TIMER in changes:
        run("systemctl","disable","--now",TIMER.name)
    if ARCHIVE in changes:
        run("systemctl","disable",ARCHIVE.name)
    if UNIT in changes:
        run("systemctl", "disable", "--now", UNIT.name)
    for path, (data, expected) in changes.items():
        replace(path, data, expected)
    if PROXY in changes:
        run("nginx", "-t", "-q")
        run("systemctl", "reload", "nginx")
    if any(u in changes for u in UNITS):
        run("systemctl", "daemon-reload")
    if APP / "app.py" in changes or any(k in get_json(8787, "/api/ui/topbar")["modules"] for k, *_ in MODULES):
        activate(False)
    print("Editor insights rollback complete, data and assignment revisions retained")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["check", "prepare", "install", "verify", "rollback"])
    action = parser.parse_args().action
    check(SRC.parent == BASE / "releases" and re.fullmatch("[0-9a-f]{40}", SRC.name), "release path")
    check(output("findmnt", "-n", "-o", "UUID", "/mnt/data-disk") == "3e8ac4e8-7770-456d-9e89-2ec5dd405fa8", "data disk")
    with (BASE / ".deploy-lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if action=="prepare":
            account()
        elif action == "check":
            files = plan()
            print("Scoped changes", len(files), "in-process jobs clear:", main_ready())
            for path, (before, after) in files.items():
                print(str(path), hash_of(before), hash_of(after))
        elif action == "install":
            install()
        elif action == "rollback":
            rollback()
        else:
            verify(json.loads((BACKUP / "manifest.json").read_text()))
