"""Switch only the stopped R01 pilot. Keep the Windows image pin and both old profiles."""
from hashlib import sha256
import os
from pathlib import Path
import re
import shutil
import sqlite3
import sys
import tempfile

from switch import (CURRENT, PILOT, RELEASE, ROOT, UNIT, desktops, manager_ready,
                    replace, require, run, sessions, static_changes)

BEFORE = ROOT / "releases/3ad8b725d06538e52907fe1fe263a0a8bdb20859"


def stopped(pid, digest):
    with sqlite3.connect("file:state/browser.sqlite3?mode=ro", uri=True) as db:
        row = db.execute("SELECT name,desired,state,pending FROM profiles WHERE id=?", (pid,)).fetchone()
        require(row and "R01" in row[0] and row[1:] == ("stopped","stopped",None), "Stop R01 normally first")
    with sqlite3.connect("file:state/profiles/pool.sqlite3?mode=ro", uri=True) as db:
        row = db.execute("SELECT node,state FROM placement WHERE profile=?", (pid,)).fetchone()
        require(row == ("local", "stopped"), "Check R01 worker")
    require(not run("docker", "ps", "-aq", "--filter", "name=^/aib-2527ce438113-" + digest + "-"),
            "R01 still has a container")


def main(action, image):
    require(action in ("apply", "rollback", "windows", "firefox"), "Choose apply, windows, firefox or rollback")
    os.umask(0o077)
    os.chdir(ROOT)
    require(run("findmnt", "-n", "-o", "UUID", "-T", ROOT) == "3e8ac4e8-7770-456d-9e89-2ec5dd405fa8",
            "Unexpected data disk")
    require(RELEASE.parent == ROOT / "releases" and re.fullmatch("[0-9a-f]{40}", RELEASE.name), "Wrong release")
    pid = (PILOT / "profile-id").read_text().strip()
    digest = sha256(pid.encode()).hexdigest()[:24]
    require(digest == "efa0e804e72788659ce67eb4", "Wrong pilot")
    folder = ROOT / "state/profiles" / digest
    marker = folder / "native-firefox.image"
    windows = folder / "windows-pilot.image"
    require(folder.resolve() == folder and not marker.is_symlink() and not windows.is_symlink() and
            windows.read_bytes() == (PILOT / "backups/pilot.image").read_bytes(), "Unexpected Windows pilot")
    require((folder / "windows/system.qcow2").is_file() and (folder / "home").is_dir(), "Missing old profile")
    enable = action in ("apply", "firefox")
    require(re.fullmatch("sha256:[a-f0-9]{64}", image), "Use a pinned Firefox image")
    if enable:
        require(run("docker","image","inspect","--format","{{.Id}}",image) == image, "Image missing")
    old = marker.read_bytes() if marker.exists() else None
    require(old is None or old.decode().strip() == image, "Unexpected Firefox marker")
    source = BEFORE if action == "apply" else RELEASE
    target = BEFORE if action == "rollback" else RELEASE
    restart = source != target
    require(CURRENT.resolve() == source and manager_ready(source), "Check current release")
    stopped(pid, digest)
    changes = list(static_changes(source, target)) if restart else []
    backup = Path(tempfile.mkdtemp(prefix=RELEASE.name+"-"+action+"-",dir=ROOT / "backups"))
    print("backup", backup, flush=True)
    (backup / "prior-release").write_text(str(source)+"\n")
    (backup / "selected-image").write_text(image+"\n")
    if old is not None:
        shutil.copy2(marker, backup / marker.name)
    shutil.copy2(windows, backup / windows.name)
    for i, (path, *_) in enumerate(changes):
        shutil.copy2(path, backup / (str(i)+"-"+path.name))
    original = desktops()
    (backup / "pre.containers").write_text("\n".join(original)+"\n")
    if restart:
        require(not sessions(), "An active remote screen would be interrupted")
        run("systemctl", "stop", UNIT)
    changed = []
    marked = False
    try:
        with (folder / "lock").open("a+b") as lock:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX)
            stopped(pid, digest)
            require(CURRENT.resolve() == source and (marker.read_bytes() if marker.exists() else None) == old,
                    "Pilot changed during preparation")
            for path, before, after, mode in changes:
                require(path.read_bytes() == before, "Static assets changed concurrently")
                replace(path, after, mode)
                changed.append((path,before,after,mode))
            if enable:
                replace(marker, (image+"\n").encode(), 0o600)
            else:
                marker.unlink(missing_ok=True)
            marked = True
            if restart:
                (backup / "next").symlink_to(target)
                os.replace(backup / "next", CURRENT)
        if restart:
            run("systemctl","start",UNIT)
            require(manager_ready(target), "Manager did not start")
    except BaseException:
        if restart and CURRENT.resolve() == target:
            run("systemctl","stop",UNIT)
            (backup / "prior").symlink_to(source)
            os.replace(backup / "prior", CURRENT)
        if marked:
            if old is None:
                marker.unlink(missing_ok=True)
            else:
                replace(marker, old, 0o600)
        for path,before,after,mode in changed:
            if path.read_bytes() == after:
                replace(path, before, mode)
        if restart:
            run("systemctl","start",UNIT)
        raise
    after = desktops()
    (backup / "post.containers").write_text("\n".join(after)+"\n")
    print("release", target.name, "Firefox", marker.exists(), "unchanged active desktops", original == after)


if __name__ == "__main__":
    main(*sys.argv[1:])
