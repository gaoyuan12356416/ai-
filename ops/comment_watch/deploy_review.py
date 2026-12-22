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
    units=lanes if youtube_only or scope in ("fb-owner","fb-rotation","fb-pair") else (*lanes,"web")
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
    if scope in ("fb-rotation","fb-pair"):
        import grant_913 as grant
        import schedule_913 as schedule
        import install_913 as installer
        from install import UNITS
        queue=grant.read(schedule.STATE)
        if (output("systemctl","show",installer.SERVICE,"-p","MainPID","--value")!="0" or
            (scope=="fb-rotation" and (queue["phase"]!="cooldown" or not schedule.MARKER.exists())) or
            (scope=="fb-pair" and (queue["phase"]!="active" or queue["next"]<=grant.ts()
                                   or schedule.MARKER.exists() or schedule.PAUSE.exists()))):
            raise RuntimeError("grant service or restriction state changed")
        shutil.copytree(grant.ROOT,dest/"grants")
        shutil.copy2(UNITS/installer.SERVICE,dest/installer.SERVICE)
        shutil.copy2(schedule.PUBLIC,dest/"grant913.json")
    print("backup",dest,flush=True)
    switch(previous,SRC,scope)
    if scope=="fb-pair":
        import fcntl
        with (grant.ROOT/'schedule.lock').open('a') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            if ((UNITS/installer.SERVICE).read_bytes()!=(dest/installer.SERVICE).read_bytes()
                    or grant.read(schedule.STATE)!=queue):raise RuntimeError("concurrent change")
            copy_file(UNITS/installer.SERVICE,installer.FILES[installer.SERVICE])
            run("systemctl","daemon-reload")
            run("systemd-analyze","verify",UNITS/installer.SERVICE)
            run("systemctl","is-active",installer.TIMER,unit("fb"))
            if output("systemctl","show",installer.SERVICE,"-p","WorkingDirectory","--value")!=str(SRC):
                raise RuntimeError("grant service directory")
            schedule.rotation.start_pair(schedule,"1449123458287939")
        print("ready",grant.read(schedule.PUBLIC),flush=True)
    if scope=="fb-rotation":
        # The old timer is still in local cooldown. Bind just its oneshot to
        # this release. Activation must finish without any remote grant call.
        if (UNITS/installer.SERVICE).read_bytes()!=(dest/installer.SERVICE).read_bytes():
            raise RuntimeError("grant unit changed")
        copy_file(UNITS/installer.SERVICE,installer.FILES[installer.SERVICE])
        run("systemctl","daemon-reload")
        run("systemd-analyze","verify",UNITS/installer.SERVICE)
        run("systemd-run","--quiet","--wait","--pipe","-p","EnvironmentFile=/etc/fb-auto-post.env",
            "-p","WorkingDirectory="+str(SRC),"/usr/bin/python3","-B","schedule_913.py","--activate-ai","--ai")
        run("systemctl","start",installer.SERVICE)
        run("systemctl","is-active",installer.TIMER)
        current=grant.read(schedule.STATE)
        before=grant.read(dest/"grants"/"schedule.json")
        if (current["phase"]!="cooldown" or current["last_write"]!=before["last_write"]
            or current["next"]!=before["next"]):raise RuntimeError("cooldown changed")
        print("verified",grant.read(schedule.PUBLIC))

if __name__=="__main__":
    if output("findmnt","-no","UUID","/mnt/data-disk")!="3e8ac4e8-7770-456d-9e89-2ec5dd405fa8":raise RuntimeError("data disk")
    op,arg=sys.argv[1:]
    if op=="deploy":deploy(arg)
    elif op=="deploy-cards":deploy(arg,"fb-cards")
    elif op=="deploy-owner":deploy(arg,"fb-owner")
    elif op=="deploy-rotation":deploy(arg,"fb-rotation")
    elif op=="deploy-pair":deploy(arg,"fb-pair")
    elif op=="rollback":
        dest=Path(arg).resolve()
        if dest.parent!=BACK or (dest/"new").read_text()!=SRC.name:raise RuntimeError("wrong backup")
        scope=(dest/"scope").read_text() if (dest/"scope").exists() else ""
        if scope in ("fb-rotation","fb-pair"):
            # Older code cannot handle the new recipients. Keep live state intact.
            # Pause this timer only, keep all receipts and let any active job drain.
            import install_913 as installer
            run("systemctl","disable","--now",installer.TIMER)
            while output("systemctl","show",installer.SERVICE,"-p","MainPID","--value")!="0":time.sleep(2)
        switch(SRC,BASE/"releases"/(dest/"previous").read_text(),scope)
    else:raise ValueError("operation")
