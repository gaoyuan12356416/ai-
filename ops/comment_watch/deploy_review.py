"""Code-only release / rollback. Never restore a database or resend a request."""
from contextlib import closing
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import sys
import time
from install import APP,BACK,BASE,HTML,LANES,LIVE,POLICY,SRC,copy_file,output,run,source,unit

ASSETS=["comment-watch."+ext for ext in ("css","js","html")]
ROOTS=[APP/"static",HTML]

def check(previous,target):
    if not LIVE.is_symlink() or LIVE.resolve()!=previous or not (target/"run.py").is_file():
        raise RuntimeError("release changed")
    for root in ROOTS:
        for name in ASSETS:
            if (root/name).read_bytes()!=(previous/name).read_bytes():
                raise RuntimeError("concurrent asset change: "+name)

def switch(previous,target,scope=""):
    check(previous,target)
    changed={p.name for p in (*previous.iterdir(),*target.iterdir()) if p.is_file() and
             (not (previous/p.name).exists() or not (target/p.name).exists() or
              (previous/p.name).read_bytes()!=(target/p.name).read_bytes())}
    youtube_only=changed<={"youtube.py","backfill_text.py","test_review.py","deploy_review.py"}
    lanes=("youtube",) if youtube_only else ("fb",) if scope else LANES
    units=lanes if youtube_only or scope=="fb-owner" else (*lanes,"web")
    assets=[] if youtube_only else [name for name in ASSETS if name in changed]
    link=LIVE.with_name("next-review-"+str(os.getpid()))
    link.symlink_to(target)
    os.replace(link,LIVE)
    try:
        # SIGTERM stops intake. systemd waits for outstanding accounts and restores.
        run("systemctl","restart",*(unit(lane) for lane in lanes))
        if "web" in units:run("systemctl","restart",unit("web"))
        for lane in units:
            # Type=simple may report a PID before the child has changed cwd.
            for _ in range(80):
                pid=output("systemctl","show",unit(lane),"-p","MainPID","--value")
                if pid!="0" and Path("/proc",pid,"cwd").resolve()==target:
                    if lane!="web" or output("systemctl","is-active",unit(lane))=="active":break
                time.sleep(.2)
            else:raise RuntimeError("service "+lane)
        for root in ROOTS:
            for name in assets:
                if (root/name).read_bytes()!=(previous/name).read_bytes():raise RuntimeError("asset changed")
                copy_file(root/name,(target/name).read_bytes())
        check(target,target)
    except Exception:
        if LIVE.resolve()==target:
            link.symlink_to(previous)
            os.replace(link,LIVE)
            for root in ROOTS:
                for name in assets:
                    if (root/name).read_bytes()==(target/name).read_bytes():
                        copy_file(root/name,(previous/name).read_bytes())
            run("systemctl","restart",*(unit(lane) for lane in units))
        raise
    print("active",target,flush=True)

def deploy(old,scope=""):
    if not re.fullmatch("[a-f0-9]{40}",old):raise ValueError("old")
    previous=BASE/"releases"/old
    check(previous,SRC)
    dest=BACK/("review-"+str(int(time.time())))
    dest.mkdir(mode=0o700)
    (dest/"previous").write_text(old)
    (dest/"new").write_text(SRC.name)
    if scope:(dest/"scope").write_text(scope)
    for name in ASSETS:shutil.copy2(HTML/name,dest/name)
    shutil.copy2(POLICY,dest/POLICY.name)
    for lane in (("fb",) if scope else LANES):
        with closing(source(BASE/lane/"events.sqlite3")) as db, closing(sqlite3.connect(str(dest/(lane+".sqlite3")))) as snap:
            db.backup(snap)
            if snap.execute("pragma quick_check").fetchone()[0]!="ok":raise RuntimeError("backup "+lane)
    print("backup",dest,flush=True)
    switch(previous,SRC,scope)

if __name__=="__main__":
    if output("findmnt","-no","UUID","/mnt/data-disk")!="3e8ac4e8-7770-456d-9e89-2ec5dd405fa8":raise RuntimeError("data disk")
    op,arg=sys.argv[1:]
    if op=="deploy":deploy(arg)
    elif op=="deploy-cards":deploy(arg,"fb-cards")
    elif op=="deploy-owner":deploy(arg,"fb-owner")
    elif op=="rollback":
        dest=Path(arg).resolve()
        if dest.parent!=BACK or (dest/"new").read_text()!=SRC.name:raise RuntimeError("wrong backup")
        scope=(dest/"scope").read_text() if (dest/"scope").exists() else ""
        switch(SRC,BASE/"releases"/(dest/"previous").read_text(),scope)
    else:raise ValueError("operation")
