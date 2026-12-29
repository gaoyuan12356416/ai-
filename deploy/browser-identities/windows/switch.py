"""R01 only. Run from an archived release with its venv: switch.py check|apply|rollback."""
from hashlib import sha256
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time

ROOT = Path("/mnt/data-disk/browser-identities")
PILOT = ROOT / "pilots/r01-windows-20261229"
RELEASE = Path(__file__).resolve().parents[3]
CURRENT = ROOT / "current"
STATIC = (Path("/root/drama_material_service/static"), Path("/usr/share/nginx/html"))
UNIT = "browser-identities.service"


def require(ok, detail):
    if not ok:
        raise RuntimeError(detail)


def run(*args):
    return subprocess.check_output(args, text=True).strip()


def sessions():
    return run("ss", "-Htn", "state", "established", "( sport = :18995 )")


def desktops():
    return sorted(run("docker", "ps", "--no-trunc", "--filter", "name=^/aib-2527ce438113-",
                      "--format", "{{.Names}} {{.ID}}").splitlines())


def check_idle(pid, worker):
    require(not sessions(), "An open remote screen would be interrupted")
    with sqlite3.connect("file:state/browser.sqlite3?mode=ro", uri=True) as db:
        row = db.execute("SELECT p.name,p.desired,p.state,p.pending FROM profiles p WHERE p.id=?", (pid,)).fetchone()
        require(row and "R01" in row[0] and row[1:] == ("stopped", "stopped", None), "Stop R01 normally first")
        require(not db.execute("SELECT 1 FROM profiles WHERE state IN ('starting','stopping','unknown') "
                               "OR (desired='running') != (state='running')").fetchone(), "Desktop in transition")
    with sqlite3.connect("file:state/profiles/pool.sqlite3?mode=ro", uri=True) as db:
        place = db.execute("SELECT node,state FROM placement WHERE profile=?", (pid,)).fetchone()
        require(place == ("local", "stopped"), "R01 must be stopped on the original node")
    require(not run("docker", "ps", "-a", "--filter", "name=^/aib-2527ce438113-" + worker + "-",
                    "--format", "{{.Names}}"), "R01 still has a container")


def manager_ready(release):
    for _ in range(40):
        pid = run("systemctl", "show", "-p", "MainPID", "--value", UNIT)
        if pid != "0" and Path("/proc", pid, "cwd").resolve() == release:
            try:
                if run("curl", "--noproxy", "*", "-s", "--max-time", "2", "-o", "/dev/null",
                       "-w", "%{http_code}", "http://127.0.0.1:18995/api/browser/session") == "401":
                    return True
            except subprocess.CalledProcessError:
                pass
        time.sleep(.3)
    return False


def replace(path, content, mode):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        f.write(content)
        os.fchmod(f.fileno(), mode)
    os.replace(f.name, path)


def static_changes(source, target):
    name = "browser-identities.js"
    old, new = [(r / "static" / name).read_bytes() for r in (source, target)]
    start, end = [(name + "?v=" + sha256(js).hexdigest()[:12]).encode() for js in (old, new)]
    require(end in (target / "static/browser-identities.html").read_bytes(), "Inconsistent target asset")
    for folder in STATIC:
        path = folder / "browser-identities.html"
        html = path.read_bytes()
        require(html.count(start) == 1 and (folder / name).read_bytes() == old, "Concurrent asset revision")
        for asset, before, after in ((folder / name, old, new), (path, html, html.replace(start, end))):
            require(not asset.is_symlink() and asset.stat().st_uid == 0, "Unexpected static file owner")
            yield asset, before, after, asset.stat().st_mode & 0o777


def retire_linux_lock(work, pins, backup):
    # Linux Chrome's process singleton uses a container-specific hostname.
    data = work / "home/data"
    lock = data / "SingletonLock"
    if not lock.is_symlink():
        return
    require(data.resolve() == data, "Unexpected profile directory")
    previous = dict(line.split() for line in (pins / "linux.containers").read_text().splitlines())
    name = "aib-2527ce438113-" + work.name + "-chrome"
    owner = previous[name][:12]
    require(re.fullmatch("[0-9a-f]{12}", owner) and re.fullmatch(owner + "-[0-9]+", os.readlink(lock)),
            "Verify Linux lock owner before rollback")
    containers = run("docker", "ps", "-aq", "--no-trunc").splitlines()
    if containers:
        mounts = run("docker", "inspect", "--format", "{{range .Mounts}}{{println .Source}}{{end}}", *containers)
        require(str(work / "home") not in mounts and not any(c.startswith(owner) for c in containers),
                "Existing Chrome volume or lock owner")
    for name in ("SingletonCookie", "SingletonSocket", "SingletonLock"):
        if (data / name).is_symlink():
            os.replace(data / name, backup / name)


def main(action):
    require(action in ("check", "apply", "rollback"), "Specify check, apply or rollback")
    os.umask(0o077)
    os.chdir(ROOT)
    require(run("findmnt", "-n", "-o", "UUID", "-T", ROOT) == "3e8ac4e8-7770-456d-9e89-2ec5dd405fa8",
            "Unexpected data disk")
    require(RELEASE.parent == ROOT / "releases" and re.fullmatch("[0-9a-f]{40}", RELEASE.name),
            "Use the deployed archive")
    pid = (PILOT / "profile-id").read_text().strip()
    worker = sha256(pid.encode()).hexdigest()[:24]
    require(worker == "efa0e804e72788659ce67eb4", "Wrong pilot")
    work = ROOT / "state/profiles" / worker
    pins = PILOT / "backups"
    old = ROOT / "releases" / (pins / "prior-release").read_text().strip()
    reverse = action == "rollback"
    source, target = (RELEASE, old) if reverse else (old, RELEASE)
    image = (pins / "pilot.image").read_bytes()
    flag = work / "windows-pilot.image"
    require(CURRENT.is_symlink() and CURRENT.resolve() == source and manager_ready(source), "Unexpected manager")
    require(not flag.is_symlink() and (flag.read_bytes() == image if reverse else not flag.exists()), "Pilot changed")
    check_idle(pid, worker)
    changes = list(static_changes(source, target))
    original = desktops()
    require(work.resolve() == work and (work / "home").is_dir(), "Missing Linux profile")
    if not reverse:
        disk = work / "windows/system.qcow2"
        require(disk.resolve() == disk and disk.is_file() and disk.stat().st_uid == 10001, "Missing disk")
        media = disk.with_name("firefox.iso")
        require(media.is_file() and not media.is_symlink() and media.stat().st_uid == 0, "Missing Firefox")
        require(run("docker", "image", "inspect", "--format", "{{.Id}}", image.decode().strip()) ==
                image.decode().strip(), "Image changed")
    if action == "check":
        print("R01 stopped, release and static assets match")
        return
    backup = Path(tempfile.mkdtemp(prefix=RELEASE.name + "-" + action + "-", dir=ROOT / "backups"))
    print("backup", backup, flush=True)
    (backup / "prior-release").write_text(str(source) + "\n")
    (backup / "pre-switch.containers").write_text("\n".join(original) + "\n")
    for i, (path, *_) in enumerate(changes):
        shutil.copy2(path, backup / (str(i) + "-" + path.name))
    for name in ("browser.sqlite3", "profiles/pool.sqlite3"):
        with sqlite3.connect("file:state/" + name + "?mode=ro", uri=True) as current, \
                sqlite3.connect(backup / Path(name).name) as saved:
            current.backup(saved)
            require(saved.execute("PRAGMA quick_check").fetchone() == ("ok",), "Backup failed")
    if reverse:
        shutil.copy2(flag, backup / flag.name)
    else:
        run("cp", "-a", "--reflink=auto", work / "home", backup / "R01.home")
    check_idle(pid, worker)
    require(CURRENT.resolve() == source and desktops() == original, "State changed")
    changed = []
    marker_changed = False
    try:
        run("systemctl", "stop", UNIT)
        check_idle(pid, worker)
        require(CURRENT.resolve() == source and desktops() == original, "State changed")
        for path, before, after, mode in changes:
            require(path.read_bytes() == before, "Static assets changed during switch")
            replace(path, after, mode)
            changed.append((path, before, after, mode))
        if reverse:
            retire_linux_lock(work, pins, backup)
            flag.unlink()
        else:
            replace(flag, image, 0o600)
        marker_changed = True
        (backup / "next").symlink_to(target)
        os.replace(backup / "next", CURRENT)
        run("systemctl", "start", UNIT)
        require(manager_ready(target), "Manager health check failed")
    except BaseException:
        if CURRENT.resolve() == target:
            check_idle(pid, worker)
            run("systemctl", "stop", UNIT)
            (backup / "restore").symlink_to(source)
            os.replace(backup / "restore", CURRENT)
        if marker_changed:
            if reverse:
                replace(flag, image, 0o600)
            else:
                flag.unlink()
        for path, before, after, mode in changed:
            if path.read_bytes() == after:
                replace(path, before, mode)
        run("systemctl", "start", UNIT)
        require(manager_ready(source), "Inspect manager status")
        raise
    final = desktops()
    (backup / "post-switch.containers").write_text("\n".join(final) + "\n")
    print("manager", target.name, "401 verified, prior desktops unchanged:", original == final)


if __name__ == "__main__":
    main(sys.argv[1])
