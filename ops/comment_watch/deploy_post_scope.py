"""Deploy only social YouTube, X and TikTok readers. No grants or publisher restarts."""
from contextlib import closing
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import time
from install import APP, BACK, BASE, HTML, LIVE, SRC, copy_file, output, run, source, unit

LANES=("youtube","x","tt")
ASSETS=("comment-watch.js","comment-watch.html")
ROOTS=(HTML,APP/"static")


def old_asset(name,previous):
    if name.endswith(".html"):
        # The shared navigation version was updated after the last social release.
        return (SRC/name).read_bytes().replace(b"1224-ai-posts",b"1222-1-248")
    return (previous/name).read_bytes()


def replace_link(before,after):
    if LIVE.resolve()!=before:raise RuntimeError("concurrent release")
    tmp=LIVE.with_name("next-scope-"+str(os.getpid()))
    tmp.symlink_to(after)
    os.replace(tmp,LIVE)


def deploy(old):
    previous=LIVE.resolve()
    if previous.name!=old or SRC.parent!=BASE/"releases" or previous==SRC:
        raise RuntimeError("release changed")
    for lane in LANES:
        if output("systemctl","is-active",unit(lane))!="active":raise RuntimeError(lane)
    for root in ROOTS:
        for name in ASSETS:
            if (root/name).read_bytes()!=old_asset(name,previous):raise RuntimeError("concurrent "+name)
    dest=BACK/("ai-posts-"+str(int(time.time())))
    dest.mkdir(mode=0o700)
    (dest/"previous").write_text(old)
    (dest/"new").write_text(SRC.name)
    for name in ASSETS:shutil.copy2(HTML/name,dest/name)
    for lane in LANES:
        pid=output("systemctl","show",unit(lane),"-p","MainPID","--value")
        (dest/(lane+".release")).write_text(str(Path("/proc",pid,"cwd").resolve()))
        with closing(source(BASE/lane/"events.sqlite3")) as db, closing(sqlite3.connect(str(dest/(lane+".sqlite3")))) as snap:
            db.backup(snap)
            if snap.execute("pragma quick_check").fetchone()[0]!="ok":raise RuntimeError("backup "+lane)
    print("backup",dest,flush=True)
    replace_link(previous,SRC)
    # Workers exit their intake loops on SIGTERM, drain futures and keep their ledgers.
    run("systemctl","restart",*(unit(lane) for lane in LANES))
    for lane in LANES:
        for _ in range(80):
            pid=output("systemctl","show",unit(lane),"-p","MainPID","--value")
            if pid!="0" and Path("/proc",pid,"cwd").resolve()==SRC:break
            time.sleep(.25)
        else:raise RuntimeError("verify service "+lane)
        print(lane,pid,flush=True)
    for root in ROOTS:
        for name in ASSETS:
            if (root/name).read_bytes()!=(dest/name).read_bytes():raise RuntimeError("asset changed")
            copy_file(root/name,(SRC/name).read_bytes())
    print("active",SRC,flush=True)


def rollback(folder):
    dest=Path(folder).resolve()
    if dest.parent!=BACK or (dest/"new").read_text()!=SRC.name or LIVE.resolve()!=SRC:
        raise RuntimeError("not the active release")
    previous=BASE/"releases"/(dest/"previous").read_text().strip()
    if not (previous/"run.py").is_file():raise RuntimeError("missing previous version")
    # The old readers include external posts. Do not activate them automatically.
    run("systemctl","stop",*(unit(lane) for lane in LANES))
    replace_link(SRC,previous)
    for root in ROOTS:
        for name in ASSETS:
            if (root/name).read_bytes()==(SRC/name).read_bytes():copy_file(root/name,(dest/name).read_bytes())
    print("Previous files restored. YouTube, X and TT readers stopped to preserve AI-only scope.")


if __name__=="__main__":
    if output("findmnt","-no","UUID","/mnt/data-disk")!="3e8ac4e8-7770-456d-9e89-2ec5dd405fa8":
        raise RuntimeError("data disk")
    cmd,arg=sys.argv[1:]
    {"deploy":deploy,"rollback":rollback}[cmd](arg)
