"""Scoped upgrades after first install. No portal, scheduler, API or credential writes."""
import fcntl
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

SRC = Path(__file__).resolve().parents[2]
BASE = Path("/mnt/data-disk/netshort")
BACKUP = BASE / "deployments" / SRC.name
UNIT = Path("/etc/systemd/system/netshort-cps.service")
NAME = UNIT.name
ROOTS = [Path("/root/drama_material_service/static"), Path("/usr/share/nginx/html")]
PRIOR = {"js":"858cba20536f4a9fe75230312b666efe681c62158eab5f3997e885317878cc26",
         "css":"26c7e9d9fdace7d41f6472d0644968b724c59c0a62f1fef2b3ce7405ca5db664",
         "html":"590a3951b2def33d82b23dc73bf2e9907f2da3d4d611dd0ab49baa621ed93e79"}
PREVIOUS = "b21da7aea81d8835b8c9e8c214f5be08fe0ad95c"


def guard(ok, reason):
    if not ok:
        raise RuntimeError(reason)


def plan():
    template = (SRC/"ops/netshort/netshort-cps.service").read_bytes()
    previous = template.replace(b"@SOURCE@", os.fsencode(BASE/"releases"/PREVIOUS))
    yield UNIT, hashlib.sha256(previous).hexdigest(), template.replace(b"@SOURCE@", os.fsencode(SRC))
    for ext, digest in PRIOR.items():
        for directory in ROOTS:
            target = directory/("netshort-library."+ext)
            yield target, digest, (SRC/"static"/target.name).read_bytes()


def matches(path, digest):
    return not path.is_symlink() and hashlib.sha256(path.read_bytes()).hexdigest() == digest


def replace(path, data, expected):
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".ns-", delete=False) as f:
        f.write(data)
        tmp = Path(f.name)
    try:
        os.chmod(tmp, path.stat().st_mode & 0o777)
        guard(matches(path, expected), "Concurrent change "+str(path))
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def check():
    for f in (BASE/"data").glob("*/last-sync.json"):
        states = json.loads(f.read_text())
        guard(not any(d.get("state")=="running" for d in states.values()), "NetShort sync in progress")
        uri = (f.parent/"library.sqlite3").as_uri()+"?mode=ro"
        with sqlite3.connect(uri, uri=True) as db:
            guard(not db.execute("SELECT 1 FROM links WHERE status='pending' LIMIT 1").fetchone(),
                  "Pending link creation")


def start():
    subprocess.run(["systemctl","daemon-reload"],check=True)
    subprocess.run(["systemctl","restart",NAME],check=True)
    for _ in range(60):
        try:
            with urllib.request.urlopen("http://127.0.0.1:19091/health",timeout=2) as r:
                if json.load(r).get("ready"):
                    return
        except OSError:
            pass
        time.sleep(0.5)
    raise RuntimeError("Service did not start")


def change(reverse):
    check()
    if not reverse:
        BACKUP.mkdir(mode=0o700, exist_ok=True)
    tasks = []
    for i, (path, before, new) in enumerate(plan()):
        after = hashlib.sha256(new).hexdigest()
        old = BACKUP/("before-"+str(i))
        guard(matches(path, after if reverse else before), "Unexpected baseline "+str(path))
        if not reverse and not old.exists():
            shutil.copy2(path, old)
        guard(matches(old, before), "Backup mismatch")
        tasks.append((path, after, old.read_bytes(), before) if reverse else (path, before, new, after))
    check()
    done = []
    try:
        for path, expected, data, target in tasks:
            prior = path.read_bytes()
            replace(path, data, expected)
            done.append((path, prior, target))
            if path == UNIT:
                start()
            guard(matches(path, target), "Activation mismatch")
    except Exception:
        for path, prior, target in reversed(done):
            if matches(path, target):
                replace(path, prior, target)
                if path == UNIT:
                    start()
        raise
    print("rollback" if reverse else "activated", SRC.name, "backups", BACKUP)


if __name__ == "__main__":
    guard(SRC.parent == BASE/"releases" and len(SRC.name)==40, "Run from staged GitHub release")
    with (BASE/"deployments"/"upgrade.lock").open("a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        guard(sys.argv[1:] in (["check"],["install"],["rollback"]), "choose check, install or rollback")
        if sys.argv[1]=="check":
            for path, digest, _ in plan():
                guard(matches(path,digest),"Baseline drift "+str(path))
            print("baseline verified")
            check()
        else:
            change(sys.argv[1]=="rollback")
