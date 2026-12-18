"""Run from the CPU GitHub checkout. Installs only the batch service and its public assets."""

import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import time
import urllib.request

BASE = Path("/mnt/data-disk/clip-batches")
CURRENT = Path("/opt/clip-batches/current")
SERVICE = "clip-batches.service"
UNIT = Path("/etc/systemd/system") / SERVICE
ROUTE = Path("/etc/nginx/default.d/clip-batches.conf")
STATIC = [Path("/root/drama_material_service/static"), Path("/usr/share/nginx/html")]
NAV_HASH = "02cfbf8fe5b497920893e7a379d05dde4214ab96411d7b62488c2e59cf39c6fd"
REV = "2335e0a77f5373d85a398bb64d4bb3820eb9e96c"


def require(ok, text):
    if not ok:
        raise RuntimeError(text)


def run(*args):
    subprocess.run(args, check=True)


def read(*args):
    return subprocess.check_output(args, text=True).strip()


def sha(blob):
    return hashlib.sha256(blob).hexdigest()


def write(path, content):
    temp = path.with_name("." + path.name + ".clip-tmp")
    temp.write_bytes(content)
    temp.chmod(0o644)
    os.replace(temp, path)


def snapshot(db, to):
    with sqlite3.connect(f"file:{db}?mode=ro", uri=True) as a, sqlite3.connect(to) as b:
        a.backup(b, pages=1000)
        require(b.execute("PRAGMA quick_check").fetchone()[0] == "ok", "SQLite backup failed")


def stage(version):
    require(
        re.fullmatch("[a-f0-9]{40}", version) and version == read("git", "rev-parse", "HEAD"),
        "wrong git version",
    )
    require(not read("git", "status", "--porcelain", "--untracked-files=no"), "dirty source")
    require(Path("/opt/ai-video-editing/current").resolve().name == REV, "editor release changed")
    target = BASE / "releases" / version
    target.mkdir(parents=True, exist_ok=False)
    for package in ("ai_video_editing", "clip_batches"):
        shutil.copytree(
            Path("features") / package, target / package, ignore=shutil.ignore_patterns("__pycache__")
        )
    # The GPU upload client was only installed on the GPU. The CPU package
    # retains da70592f's older client with the same frame arithmetic.
    live_versions = {
        "render_worker.py":"f66ca8a3821aee46b3970af122aabd0e7af21cd39354afa3d3cfb245a22f1022",
        "youtube_material_io.py":"7d0e8cb5e34a2163f64ffac5ceb660320cbaca30da6019c84d1c85ff851a48a9",
    }
    for item in (target / "ai_video_editing").glob("*.py"):
        live = Path("/opt/ai-video-editing/current/ai_video_editing") / item.name
        require(sha(live.read_bytes()) == live_versions.get(item.name,sha(item.read_bytes())),
                "editor source drift: " + item.name)
    (target / "VERSION").write_text(version)
    run("/usr/bin/python3", "-m", "compileall", "-q", str(target))
    print("staged", target)


def files():
    targets = {
        UNIT: Path("ops/clip-batches/clip-batches.service").read_bytes(),
        ROUTE: Path("ops/clip-batches/clip-batches.conf").read_bytes(),
    }
    nav = Path("static/quick-nav.js").read_bytes()
    token = sha(nav)[:12].encode()
    for base in STATIC:
        require(sha((base / "quick-nav.js").read_bytes()) == NAV_HASH, "production navigation changed")
        for name in ["clip-batches.html", "clip-batches.js", "clip-batches.css"]:
            dest = base / name
            require(not dest.exists(), "unexpected existing file " + str(dest))
            targets[dest] = (Path("static") / name).read_bytes()
        targets[base / "quick-nav.js"] = nav
        for name in ("index.html", "video-editing.html", "video-editing-ai.html"):
            dest = base / name
            html = dest.read_bytes()
            changed, n = re.subn(
                rb'/quick-nav\.js(?:\?v=[a-zA-Z0-9_-]+)?"', b"/quick-nav.js?v=" + token + b'"', html
            )
            require(n == 1, "navigation tag changed: " + name)
            targets[dest] = changed
    return targets


def rollback(folder):
    record = json.loads((folder / "manifest.json").read_text())
    release = Path(record["release"])
    require(not CURRENT.is_symlink() or CURRENT.resolve() == release, "newer version active")
    if UNIT.exists():
        run("systemctl", "disable", "--now", SERVICE)
    for key, data in record["files"].items():
        dest = Path(key)
        if dest.exists() and sha(dest.read_bytes()) not in (data["after"], data["before"]):
            if dest.name in ("index.html", "video-editing.html", "video-editing-ai.html"):
                print("preserved concurrent HTML edits", key)
                continue
            raise RuntimeError("Reconcile concurrent update: " + key)
        if data["before"]:
            write(dest, (folder / data["backup"]).read_bytes())
        elif dest.exists():
            dest.unlink()
    if CURRENT.is_symlink():
        CURRENT.unlink()
    run("systemctl", "daemon-reload")
    run("nginx", "-t")
    run("systemctl", "reload", "nginx")
    print("rollback complete, operational data retained")


def install(version):
    release = BASE / "releases" / version
    require(
        read("git", "rev-parse", "HEAD") == version and (release / "VERSION").read_text() == version,
        "release mismatch",
    )
    require(not read("git", "status", "--porcelain", "--untracked-files=no"), "dirty source")
    require(not os.path.lexists(CURRENT) and not UNIT.exists() and not ROUTE.exists(), "already installed")
    require(not read("ss", "-H", "-ltn", "sport = :18973"), "port occupied")
    targets = files()
    folder = BASE / "backups" / (datetime.datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + version[:10])
    folder.mkdir(parents=True, mode=0o700)
    entries = {}
    for i, (dest, body) in enumerate(targets.items()):
        copy = "previous-" + str(i)
        if dest.exists():
            shutil.copy2(dest, folder / copy)
        entries[str(dest)] = dict(
            before=sha((folder / copy).read_bytes()) if dest.exists() else "", backup=copy, after=sha(body)
        )
    snapshot("/mnt/data-disk/ai-video-editing/editor.sqlite3", folder / "editor.sqlite3")
    if (BASE / "state/batches.sqlite3").exists():
        snapshot(BASE / "state/batches.sqlite3", folder / "batches.sqlite3")
    (folder / "manifest.json").write_text(json.dumps(dict(release=str(release), files=entries), indent=2))
    shutil.copy2(__file__, folder / "deploy.py")
    print("backup", folder, flush=True)
    CURRENT.parent.mkdir(exist_ok=True)
    (BASE / "state").mkdir(mode=0o700, exist_ok=True)
    CURRENT.symlink_to(release)
    try:
        write(UNIT, targets[UNIT])
        run("systemctl", "daemon-reload")
        run("systemctl", "enable", "--now", SERVICE)
        for i in range(30):
            try:
                with urllib.request.urlopen("http://127.0.0.1:18973/local-health", timeout=2) as r:
                    if json.load(r) == dict(ready=True, version=version):
                        break
            except OSError:
                pass
            time.sleep(1)
        else:
            raise RuntimeError("new service did not become ready")
        write(ROUTE, targets[ROUTE])
        run("nginx", "-t")
        run("systemctl", "reload", "nginx")
        for dest, body in targets.items():
            if dest in (ROUTE, UNIT):
                continue
            before = sha(dest.read_bytes()) if dest.exists() else ""
            require(entries[str(dest)]["before"] == before, "concurrent update: " + str(dest))
            write(dest, body)
        require(all(sha(d.read_bytes()) == sha(b) for d, b in targets.items()), "verify failed")
        print("installed", version)
    except Exception:
        rollback(folder)
        raise


if __name__ == "__main__":
    require(
        read("findmnt", "-no", "UUID", "/mnt/data-disk") == "3e8ac4e8-7770-456d-9e89-2ec5dd405fa8",
        "disk missing",
    )
    action, value = sys.argv[1:]
    if action == "rollback":
        rollback(Path(value))
    elif action == "install":
        install(value)
    elif action == "stage":
        stage(value)
    else:
        raise SystemExit("usage: stage SHA | install SHA | rollback BACKUP")
