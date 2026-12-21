"""Switch only FB daily polling and its status display. Never restore live data on rollback."""
import json, os, re, shutil, sqlite3, sys, time
from pathlib import Path
from install import APP, BACK, BASE, HTML, LIVE, SRC, copy_file, output, run, source, unit

ASSET="comment-watch.js"
STATIC=(HTML/ASSET,APP/"static"/ASSET)

def activate(previous,target):
    if LIVE.resolve()!=previous or not (target/"run.py").is_file():
        raise RuntimeError("active release changed")
    before=(previous/ASSET).read_bytes()
    after=(target/ASSET).read_bytes()
    if any(p.read_bytes()!=before for p in STATIC):raise RuntimeError("static file changed")
    link=LIVE.with_name("next-fb-"+str(os.getpid()))
    link.symlink_to(target)
    os.replace(link,LIVE)
    try:
        for p in STATIC:
            if before!=after:copy_file(p,after)
        run("systemctl","restart",unit('fb')) # service SIGTERM drains all in-flight jobs
        pid=output("systemctl","show",unit('fb'),"-p","MainPID","--value")
        for _ in range(60):
            if not Path("/proc",pid).exists():break
            if Path("/proc",pid,"cwd").resolve()==target:
                data=json.loads((BASE/"fb"/"summary.json").read_text())
                if data.get('accounts') and not data.get('fault') and data['heartbeat']>=start:
                    print("online",pid,target.name,data.get("cycle",{}))
                    return
            time.sleep(1)
        raise RuntimeError("FB health check failed")
    except Exception:
        if LIVE.resolve()==target:
            link.symlink_to(previous)
            os.replace(link,LIVE)
            for p in STATIC:
                if p.read_bytes()==after:copy_file(p,before)
            run("systemctl","restart",unit('fb'))
        raise

def deploy(previous):
    if not re.fullmatch("[a-f0-9]{40}",previous):raise ValueError("previous revision")
    old=BASE/"releases"/previous
    if LIVE.resolve()!=old:raise RuntimeError("check release")
    dest=BACK/("fb-cycle-"+str(start))
    dest.mkdir(mode=0o700)
    (dest/"previous").write_text(previous)
    (dest/"new").write_text(SRC.name)
    shutil.copy2(STATIC[0],dest/ASSET)
    with source(BASE/"fb"/"events.sqlite3") as db, sqlite3.connect(str(dest/"snapshot.sqlite3")) as snap:
        db.backup(snap)
        if snap.execute("pragma quick_check").fetchone()[0]!="ok":raise RuntimeError("backup")
    print("backup",dest,flush=True)
    activate(old,SRC)

if __name__=="__main__":
    start=int(time.time())
    if sys.argv[1]=="deploy":deploy(sys.argv[2])
    elif sys.argv[1]=="rollback":
        dest=Path(sys.argv[2]).resolve()
        if dest.parent!=BACK or (dest/"new").read_text()!=SRC.name:raise ValueError("not this backup")
        activate(SRC,BASE/"releases"/(dest/"previous").read_text())
    else:raise ValueError("operation")
