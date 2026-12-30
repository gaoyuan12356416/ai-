"""One-time local -> HK cutover. Run from the verified release with the manager venv.

Use prepare, freeze, transfer the printed archive over SSH, verify it and extract
it at the new worker, then activate SHA256. cancel restarts the old installation
before activation. To move back after use, drain-hk, copy the stopped HK home
trees listed in return.json to STAGE/return/, then rollback. No ledger restore.
"""
import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import urlopen

REL = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REL))
from features.browser_identities.pool import Pool

ROOT = Path("/mnt/data-disk/browser-identities")
STAGE = ROOT / "rollouts/hk-20261230"
BACKUP = STAGE / "backup"
STATE = ROOT / "state"
DATA = STATE / "profiles"
CURRENT = ROOT / "current"
UNIT = "browser-identities.service"
CONFIG = ROOT / "pool.json"
TARGET = STAGE / "cfg/pool.json"
STATIC = [Path("/root/drama_material_service/static"), Path("/usr/share/nginx/html")]
JS = "browser-identities.js"
HTML = "browser-identities.html"
ARCHIVE = STAGE / "profiles.tar.gz"


def check(condition, msg):
    if not condition:
        raise RuntimeError(msg)


def put(path, data, mode=0o600):
    tmp = path.with_name(path.name + ".next." + str(os.getpid()))
    with tmp.open("xb") as out:
        out.write(data)
    tmp.chmod(mode)
    os.replace(tmp, path)


def point(release):
    tmp = STAGE / ("switch." + str(os.getpid()))
    tmp.symlink_to(release, target_is_directory=True)
    os.replace(tmp, CURRENT)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def ref(js):
    return b"/browser-identities.js?v=" + digest(js)[:12].encode()


def ready():
    for _ in range(25):
        try:
            urlopen("http://127.0.0.1:18995/api/browser/session", timeout=2).close()
        except HTTPError as exc:
            if exc.code == 401:
                return True
        except OSError:
            pass
        time.sleep(.4)
    return False


def service(action):
    subprocess.run(["systemctl", action, UNIT], check=True)
    if action == "start":
        check(ready(), "manager startup failed")


def quiet():
    check(not subprocess.check_output(["ss", "-Htn", "state", "established", "( sport = :18995 )"]).strip(),
          "a viewer is connected")
    with closing(sqlite3.connect(f"file:{STATE}/browser.sqlite3?mode=ro", uri=True)) as db:
        rows = db.execute("SELECT id,state,pending FROM profiles").fetchall()
    check(all(s in ("unassigned", "stopped", "running", "error") and pending is None
              for _, s, pending in rows), "profile operation in progress")
    return sorted(p for p, _, _ in rows)


def config(file):
    return json.loads(file.read_bytes())


def homes(pids, include_missing=False):
    paths = []
    for pid in pids:
        name = digest(pid.encode())[:24]
        ff = (DATA / name / "native-firefox.image").is_file()
        home = Path(name) / ("firefox-home" if ff else "home")
        if include_missing or (DATA / home).is_dir():
            paths.append(str(home))
    return paths


def copy_db(src):
    with closing(sqlite3.connect(f"file:{src}?mode=ro", uri=True)) as db, \
            closing(sqlite3.connect(BACKUP / src.name)) as dest:
        db.backup(dest)
        check(dest.execute("PRAGMA quick_check").fetchone()[0] == "ok", "snapshot invalid")


def prepare():
    old = CURRENT.resolve()
    check(old.parent == REL.parent and old != REL and not (BACKUP / "profiles.json").exists(),
          "unexpected original release or migration already frozen")
    check(config(CONFIG).get("workers", []) == [], "unexpected remote workers")
    target = Pool(STAGE / "test/profiles", config(TARGET))
    storage = target._health("hk")
    check(storage and target.workers["local"][1] == 0, "HK unavailable")
    for i, d in enumerate(STATIC):
        js, html = (d / JS).read_bytes(), (d / HTML).read_bytes()
        check(js == (old / "static" / JS).read_bytes() and html.count(ref(js)) == 1,
              "concurrent viewer update")
        for filename, content in ((JS, js), (HTML, html)):
            put(BACKUP / f"{i}-{filename}", content)
    put(BACKUP / "release", str(old).encode())
    put(BACKUP / "storage", storage.encode())
    put(BACKUP / CONFIG.name, CONFIG.read_bytes())
    print("Prepared", REL.name, "previous", old.name)


def verify_static(before, after, write=False):
    js, dest = [(p / "static" / JS).read_bytes() for p in (before, after)]
    for d in STATIC:
        current = (d / JS).read_bytes()
        html = (d / HTML).read_bytes()
        check(current in (js, dest) and html.count(ref(js)) + html.count(ref(dest)) == 1,
              "concurrent viewer update")
        if write:
            put(d / JS, dest, 0o644)
            put(d / HTML, html.replace(ref(js), ref(dest)), 0o644)


def stop(pool, pids):
    def one(pid):
        if pool.inspect(pid)["state"] != "stopped":
            check(pool.stop(pid)["state"] == "stopped", "desktop not stopped")
            check(pool.inspect(pid)["state"] == "stopped", "desktop not idle")
    with ThreadPoolExecutor(max_workers=3) as group:
        list(group.map(one, pids))


def freeze(old):
    check(CURRENT.resolve() == old and CONFIG.read_bytes() == (BACKUP / CONFIG.name).read_bytes(),
          "manager changed")
    check(not (BACKUP / "profiles.json").exists(), "already frozen")
    verify_static(old, REL)
    pids = quiet()
    service("stop")
    try:
        check(quiet() == pids, "identity set changed")
        copy_db(STATE / "browser.sqlite3")
        copy_db(DATA / "pool.sqlite3")
        local = Pool(DATA, config(CONFIG))
        stop(local, pids)
        paths = homes(pids)
        check(paths, "no profile directories")
        subprocess.run(["tar", "-I", "pigz -p 3 -3", "-cf", str(ARCHIVE), "-C", str(DATA), *paths],
                       check=True)
        put(BACKUP / "profiles.json", json.dumps(pids).encode())
        subprocess.run(["sha256sum", str(ARCHIVE)], check=True)
        print("Stopped and archived", len(paths), "homes from", len(pids), "identities")
    except BaseException:
        service("start")
        raise


def route(pool, pids, node, storage):
    with pool._db() as db:
        db.executemany("INSERT OR REPLACE INTO placement(profile,node,storage_id,state) VALUES(?,?,?,'stopped')",
                       [(p, node, storage) for p in pids])


def offline():
    check(subprocess.call(["systemctl", "is-active", "--quiet", UNIT]) != 0, "manager still active")
    return quiet()


def restore(old, pids):
    verify_static(REL, old)
    route(Pool(DATA, config(CONFIG)), pids, "local", "local")
    put(CONFIG, (BACKUP / CONFIG.name).read_bytes())
    point(old)
    verify_static(REL, old, write=True)
    service("start")
    print("Returned to", old.name, "without restoring any database")


def activate(old, receipt):
    pids = offline()
    check(pids == config(BACKUP / "profiles.json") and CURRENT.resolve() == old, "source changed")
    check(receipt == subprocess.check_output(["sha256sum", str(ARCHIVE)]).decode().split()[0],
          "worker profile archive mismatch")
    verify_static(old, REL)
    new = Pool(DATA, config(TARGET))
    storage = new._health("hk")
    check(storage and storage == (BACKUP / "storage").read_text(), "worker storage changed")
    try:
        route(new, pids, "hk", storage)
        put(CONFIG, TARGET.read_bytes())
        point(REL)
        verify_static(old, REL, write=True)
        service("start")
    except BaseException:
        if CURRENT.resolve() == REL:
            quiet()
            service("stop")
            stop(new, pids)
        restore(old, pids)
        raise
    print("Activated", REL.name, len(pids), "identities")


def main():
    os.umask(0o077)
    check(REL.parent == ROOT / "releases" and len(REL.name) == 40, "not a verified release path")
    op = sys.argv[1]
    if op == "prepare":
        return prepare()
    old = Path((BACKUP / "release").read_text())
    if op == "freeze":
        return freeze(old)
    if op == "cancel":
        check(CURRENT.resolve() == old and CONFIG.read_bytes() == (BACKUP / CONFIG.name).read_bytes(),
              "not a frozen source")
        return service("start")
    if op == "activate":
        return activate(old, sys.argv[2])
    check(CURRENT.resolve() == REL, "rollback targets a different version")
    if op == "drain-hk":
        pids = quiet()
        service("stop")
        try:
            check(pids == offline(), "identity set changed")
            stop(Pool(DATA, config(CONFIG)), pids)
            paths = homes(pids, True)
            put(STAGE / "return.json", json.dumps(paths).encode())
            print("Copy existing listed HK homes back to STAGE/return/ before rollback.")
        except BaseException:
            service("start")
            raise
    elif op == "rollback":
        pids = offline()
        paths = config(STAGE / "return.json")
        check(paths == homes(pids, True), "identity set changed")
        verify_static(REL, old)
        for name in paths:
            src, dst = STAGE / "return" / name, DATA / name
            if dst.is_dir():
                check(src.is_dir(), "return archive incomplete")
        for name in paths:
            src, dst = STAGE / "return" / name, DATA / name
            if src.is_dir():
                prior = BACKUP / "pre-return" / name
                prior.parent.mkdir(parents=True, exist_ok=True)
                if dst.exists():
                    dst.rename(prior)
                dst.parent.mkdir(parents=True, exist_ok=True)
                src.rename(dst)
        restore(old, pids)
    else:
        sys.exit("expected prepare, freeze, cancel, activate, drain-hk, or rollback")


if __name__ == "__main__":
    main()
