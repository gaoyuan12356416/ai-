"""Stage an exact overlay of the current owners and switch only their services."""
import argparse
from pathlib import Path
import json
import os
import shutil
import subprocess
import sys
import time

SRC = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(SRC))
from scripts.deploy_social_top_percent import atomic, point, run, sha
from scripts.deploy_hit_drama_launch_window import restart_fb

HEALTH = "/opt/publish-scheduler-health/current/scripts/publish_scheduler_health.py"
DATA = Path("/mnt/data-disk")
REUSE = "features/x_material_effects/reuse.py"
REUSE_HASH = "dbcba2b86870a4c9fb59009ae66f3553a632fe348f23c9dadd52003387d96da5"
LANES = {
    "broker": ("/opt/x-material-effects/current","x-material-effects-api.service",8899,{REUSE:REUSE_HASH}),
    "x": ("/opt/x-tag-publisher/current","x-tag-auto.service",18843,{
        "features/x_auto_posts/selector.py":"20c3456736d7eac2ca0de9472bcf9c30a5d65f50509da0cc014a3d29aefd1502",
        "features/x_auto_posts/publisher.py":"04cbbcb99e797537f52601210f694ca57606d44e559f670e88a3bae5fc8de687",
        REUSE:REUSE_HASH}),
    "fb": ("/opt/fb-auto-post/current","fb-auto-post-service.service",18835,{
        "features/fb_auto_posts/core.py":"ce1575d08413321ba851f7d75a74190d7cf07c0c7605ce368e4d1fdee53785cb"}),
}


def stage(folder):
    if run("findmnt","-rn","-o","UUID","--mountpoint",DATA)!="3e8ac4e8-7770-456d-9e89-2ec5dd405fa8":
        raise ValueError("data disk not mounted")
    commit = run("git","-C",SRC,"rev-parse","HEAD")
    if run("git","-C",SRC,"status","--porcelain","--untracked-files=no") or not run("git","-C",SRC,"branch","-r","--contains",commit):
        raise ValueError("clean pushed sources required")
    for lane,(link,unit,_,files) in LANES.items():
        pid = run("systemctl","show",unit,"-p","MainPID","--value")
        for path,expected in files.items():
            if sha(Path(link)/path)!=expected or sha(Path("/proc")/pid/"cwd"/path)!=expected:
                raise ValueError(f"live source drift {lane}/{path}")
    folder.mkdir()
    folder.chmod(0o755)
    (folder/"private").mkdir(mode=0o700)
    manifest = dict(commit=commit,lanes={})
    for lane,(link,unit,port,files) in LANES.items():
        old = Path(link).resolve()
        dest = folder/("candidate-"+lane)
        dest.mkdir()
        run("cp","-a","--reflink=auto",str(old)+"/.",dest,timeout=90)
        changes = {}
        for name,prior in files.items():
            target = dest/name
            if target.is_symlink():
                target.unlink()
            if not target.resolve().is_relative_to(dest):
                raise ValueError("target outside staged release")
            raw = (SRC/name).read_bytes()
            compile(raw,name,"exec")
            atomic(target,raw)
            changes[name] = dict(before=prior,after=sha(target))
        manifest["lanes"][lane] = dict(previous=str(old), candidate=str(dest), files=changes)
    atomic(folder/"manifest.json",json.dumps(manifest,indent=2).encode())
    print("staged",commit,flush=True)


def restart_broker(unit, port):
    # Hold new localhost handshakes briefly. A client with an in-flight grant
    # finishes on the old process before the restart. The TCP stack retries SYNs.
    marker = f"repost-broker-{os.getpid()}"
    rule = ["-i","lo","-p","tcp","--dport",str(port),"--syn","-m","comment","--comment",marker,"-j","DROP"]
    timer = marker+"-release"
    pid = run("systemctl","show",unit,"-p","MainPID","--value")
    run("systemd-run","--quiet","--unit="+timer,"--on-active=25s","--","/usr/sbin/iptables","-D","INPUT",*rule)
    try:
        run("iptables","-I","INPUT","1",*rule)
        try:
            deadline = time.monotonic()+8
            while True:
                sockets = run("ss","-Hnt","state","established","sport","=",":"+str(port))
                listeners = run("ss","-Hlnt","sport","=",":"+str(port)).split()
                if not sockets and len(list(Path("/proc",pid,"task").iterdir()))==1 and listeners and listeners[1]=="0":
                    break
                if time.monotonic()>deadline:
                    raise RuntimeError("broker is handling an existing request")
                time.sleep(.15)
            run("systemctl","restart",unit,timeout=12)
            deadline = time.monotonic()+5
            while not run("ss","-Hlnt","sport","=",":"+str(port)):
                if time.monotonic()>deadline:
                    raise RuntimeError("broker listener pending")
                time.sleep(.1)
        finally:
            run("iptables","-D","INPUT",*rule)
    finally:
        subprocess.run(["systemctl","stop",timer+".timer"],capture_output=True,timeout=8)


def switch(folder,lane,action):
    row=json.loads((folder/"manifest.json").read_text())["lanes"][lane]
    link,unit,port,_ = LANES[lane]
    forward = action=="apply"
    old = Path(row["previous" if forward else "candidate"])
    dest = Path(row["candidate" if forward else "previous"])
    if Path(link).resolve()!=old:
        raise ValueError("owner link changed since stage")
    for name,hashes in row["files"].items():
        if sha(old/name)!=hashes["before" if forward else "after"] or sha(dest/name)!=hashes["after" if forward else "before"]:
            raise ValueError("owner source drift "+name)
    before=folder/f"{action}-{lane}-schedulers-before.json"
    if lane!="broker":
        run(sys.executable,HEALTH,"snapshot","--lane",lane,"--output",before)
    pid=run("systemctl","show",unit,"-p","MainPID","--value")
    try:
        point(link,dest)
        try:
            if lane=="fb":
                restart_fb(folder,action)
            elif lane=="broker":
                restart_broker(unit,port)
            else:
                if run("systemctl","show",unit,"-p","TimeoutStopUSec","--value")!="infinity":
                    raise ValueError("X owner no longer has graceful shutdown")
                run("systemctl","restart","--no-block",unit)
        except Exception:
            if (run("systemctl","show",unit,"-p","MainPID","--value")==pid
                    and run("systemctl","show",unit,"-p","ActiveState","--value")=="active"):
                point(link,old)
            raise
        deadline=time.monotonic()+100
        while True:
            active_pid=run("systemctl","show",unit,"-p","MainPID","--value")
            if active_pid not in ("0",pid) and Path("/proc",active_pid,"cwd").resolve()==dest:
                break
            if time.monotonic()>deadline:
                raise RuntimeError("graceful service switch still pending")
            time.sleep(.4)
        route="healthz" if lane=="broker" else "health"
        run("curl","--retry","15","--retry-connrefused","--retry-delay","1","--max-time","5","-fsS",f"http://127.0.0.1:{port}/{route}")
        print(json.dumps(dict(lane=lane,action=action,old_pid=pid,pid=active_pid,cwd=str(dest))),flush=True)
    finally:
        if lane!="broker":
            run(sys.executable,HEALTH,"restore","--baseline",before,"--wait-seconds","25",
                "--output",folder/f"{action}-{lane}-schedulers-after.json")


if __name__ == "__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action",choices=("stage","apply","rollback"))
    parser.add_argument("folder",type=Path)
    parser.add_argument("lane",nargs="?",choices=LANES)
    args=parser.parse_args()
    folder=args.folder.resolve()
    if DATA not in folder.parents:
        raise ValueError("release must be on data disk")
    if args.action=="stage":
        stage(folder)
    else:
        switch(folder,args.lane,args.action)
