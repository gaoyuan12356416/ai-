"""CPU rollout of independent owners. Back up code only. Never mutate business databases."""
import argparse
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import time

SRC=Path(__file__).resolve().parents[2]
BASE=SRC.parent
OPS=SRC/"ops/social-trends-1217"
DISK=Path("/mnt/data-disk")
MAIN=Path("/root/drama_material_service")
WEB=Path("/usr/share/nginx/html")
STORY=Path("/opt/story-copy/current")
TT=Path("/opt/tt-promotion/current")
BRIDGE=DISK/"pipeline-dispatch/youtube-final-source-7f4abe2d"
RPC="features/pipeline_dispatch/youtube_native.py"
HEALTH="/opt/publish-scheduler-health/current/scripts/publish_scheduler_health.py"
SYSTEM=Path("/etc/systemd/system")
API="drama-material-api.service"
PLANNER="youtube-auto-publish-worker.service"
LISTENER="pipeline-youtube-comment-readback.service"
LANES=dict(bridge=["youtube"],social=["fb","x","tt"],youtube=["youtube","x"])
OWNERS=dict(bridge=[LISTENER],social=["story-copy-worker.service","tt-promotion.service"],youtube=[API,PLANNER])
TIMER="social-trends.timer"

def check(cond,msg):
    if not cond:
        raise RuntimeError(msg)

def run(*a):
    return subprocess.check_output(list(map(str,a)),text=True).strip()

def sha(b):
    return hashlib.sha256(b).hexdigest()

def blob(b):
    return hashlib.sha1(b"blob %d\0"%len(b)+b).hexdigest()

def pid(unit):
    return int(run("systemctl","show",unit,"-p","MainPID","--value"))

def write(path,b,mode=0o644):
    path.parent.mkdir(mode=0o755,parents=True,exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent,delete=False) as f:
        if path.exists():
            st=path.stat()
            os.fchown(f.fileno(),st.st_uid,st.st_gid)
            mode=st.st_mode & 0o777
        os.fchmod(f.fileno(),mode)
        f.write(b)
    os.replace(f.name,path)

def rpc_merge(original):
    """The readback bridge has additional recovery code. Only copy the four tag hunks."""
    src=(SRC/RPC).read_text()
    code=original.decode()
    for anchor,end in [
        ('                                code = self._short_code(conn,task)\n','                            if not automatic:'),
        ('                            descriptor["request"]["production"].update(code=code,automatic=automatic)\n','                            #'),
    ]:
        check(src.count(anchor)==code.count(anchor)==1,"bridge hook drift")
        insert=src.split(anchor)[1].split(end)[0]
        check("shorts_tags" in insert and len(insert)<300,"bridge hook")
        code=code.replace(anchor,anchor+insert)
    start='    @staticmethod\n    def _short_tags('
    tail='    @staticmethod\n    def _short_code('
    check(code.count(tail)==1,"bridge code")
    code=code.replace(tail,src[src.index(start):src.index(tail)]+tail)
    old='                if details != {"title": task["title"], "description": task["description_rendered"], "size": task["source_size"], "privacy_status": privacy} or not task["source_sha256"]:\n'
    check(code.count(old)==1,"bridge upload")
    i=src.index('                expected = {"title": task["title"]')
    j=src.index('                    raise AdapterError("youtube_source_identity_changed")',i)
    return code.replace(old,src[i:j]).encode()

def files(group):
    if group in ("social","youtube"):
        for folder in ([STORY,TT] if group=="social" else [MAIN]):
            for name in ("__init__.py","locales.txt","refresh.py"):
                rel="features/social_trends/"+name
                yield folder/rel,None,(SRC/rel).read_bytes()
    if group=="bridge":
        routes=json.loads(Path("/etc/pipeline-coordinator.json").read_text())["drivers"]
        check(all([int(d["port"]) for d in routes if d["channel"]=="youtube" and family in d["families"]]==[18851]
                  for family in ("preparation","publish")),"YouTube route changed")
        check("pid=%d,"%pid(LISTENER) in run("ss","-H","-ltnp","sport = :18851"),"RPC listener changed")
        yield BRIDGE/RPC,"e30798175aadce2faaa8d9816e9624b0b9bc1023",rpc_merge((BRIDGE/RPC).read_bytes())
    elif group=="social":
        for name in ("social-trends.service",TIMER):
            yield SYSTEM/name,None,(OPS/name).read_bytes()
        for root,rel,before in (
            (STORY,"features/story_copy/store.py","80dc2f178df3ae08bbae7d1218a83981283e45b2"),
            (TT,"features/tt_promotion/pub_copy.py","16b2dee7267c08a00224a28cbdaa74b420da767a")):
            yield root/rel,before,(SRC/rel).read_bytes()
    else:
        for name,before in (
            ("shorts_copy.py","7fe64bd1e70efec149c71bd607b3f45a7876174d"),
            ("shorts_plan.py","fd04f7359e5e4312429f5c0098a4a014be16c713"),
            ("shorts_store.py","ce1b0c44db946c7eda07957885179b635524fbad")):
            rel="features/youtube_auto_publish/"+name
            yield MAIN/rel,before,(SRC/rel).read_bytes()
        for name,before in (("youtube-shorts.js","717bfdfe9f5582adbdc5d888a2143b28a7a45f41"),
                            ("youtube-shorts.html","0fa8a934f12bcc51014329acbe1f6e1da3f4cfe0")):
            for root in (MAIN/"static",WEB):
                if (root/name).resolve()==(MAIN/"static"/name).resolve() and root==WEB:
                    continue
                yield root/name,before,(SRC/"static"/name).read_bytes()

def count(file,sql):
    with closing(sqlite3.connect(file.as_uri()+"?mode=ro",uri=True,timeout=3)) as c:
        c.execute("PRAGMA query_only=ON")
        return c.execute(sql).fetchone()[0]

def busy(group):
    if group=="bridge":
        return count(DISK/"pipeline-dispatch/dispatch.sqlite3","SELECT count(*) FROM pipeline_job WHERE channel='youtube' AND status IN ('running','reserved','claimed','legacy_running')")
    if group=="social":
        return count(DISK/"story-copy/captions.sqlite3","SELECT count(*) FROM jobs WHERE state='generating'")
    return count(MAIN/"data/drama_material_jobs.sqlite3","SELECT count(*) FROM youtube_shorts_job WHERE state='preparing'")

def ready(group):
    check(all(pid(unit)>1 and run("systemctl","is-active",unit)=="active" for unit in OWNERS[group]),"owner unavailable")
    if group=="youtube":
        for unit in OWNERS[group]:
            check(run("systemctl","show",unit,"-p","TimeoutStopUSec","--value")=="infinity","graceful stop unavailable")
        check(run("systemctl","show",API,"-p","ExecStop","--value").find("pipeline_service_drain.py")>=0,"drain unavailable")
        flags=Path("/proc/%d/environ"%pid(PLANNER)).read_bytes().split(b"\0")
        check(b"PIPELINE_YOUTUBE_DISPATCH_ENABLED=1" in flags,"dispatch off")
    for path,expected,new in files(group):
        check(not path.is_symlink() and (blob(path.read_bytes()) if path.exists() else None)==expected,str(path)+" drift")
        if path.suffix==".py":
            compile(new,str(path),"exec")
        if path==BRIDGE/RPC:
            write(BASE/"candidate-bridge.py",new)
    print(group,"preflight",len(list(files(group))),"files, busy",busy(group),flush=True)

def record(path,obj):
    write(path,json.dumps(obj,indent=2).encode(),0o600)

def switch(group,action):
    backup=BASE/("backup-"+group)
    revert=action=="rollback"
    if not revert:
        ready(group)
        backup.mkdir(mode=0o700,exist_ok=False)
        manifest=[]
        for i,(path,expected,new) in enumerate(files(group)):
            path=path.resolve()
            old=path.read_bytes() if path.exists() else None
            check((blob(old) if old is not None else None)==expected,"concurrent change")
            if old is not None:
                write(backup/("%d.before"%i),old,0o600)
            write(backup/("%d.after"%i),new,0o600)
            manifest.append(dict(path=str(path),before=sha(old) if old is not None else None,after=sha(new)))
        record(backup/"manifest.json",manifest)
    manifest=json.loads((backup/"manifest.json").read_text())
    pids={u:pid(u) for u in OWNERS[group]}
    check(all(v>1 for v in pids.values()),"owner stopped")
    deadline=time.time()+1500
    while busy(group):
        check(time.time()<deadline,"resource still in use")
        time.sleep(3)
    def path(lane,when):
        return backup/(action+"-"+lane+"-"+when+".json")
    for lane in LANES[group]:
        run("python3","-B",HEALTH,"snapshot","--lane",lane,"--output",path(lane,"before"))
    if revert and group=="social" and (SYSTEM/TIMER).exists():
        run("systemctl","disable","--now",TIMER)
        while subprocess.call(["systemctl","is-active","--quiet","social-trends.service"])==0:
            time.sleep(2)
    def install(i,item):
        dest=Path(item["path"])
        old,new=("after","before") if revert else ("before","after")
        actual=sha(dest.read_bytes()) if dest.exists() else None
        if actual==item[new]:
            return
        check(actual==item[old],str(dest)+" changed since backup")
        if item[new] is None:
            dest.unlink()
        else:
            payload=(backup/("%d.%s"%(i,new))).read_bytes()
            check(sha(payload)==item[new],"backup changed")
            write(dest,payload)
    order=list(enumerate(manifest))
    try:
        if revert:
            order.reverse()
        for i,item in order:
            if not revert and item["path"].endswith((".js",".html")):
                continue
            install(i,item)
        if group=="social":
            run("systemctl","daemon-reload")
        for unit in OWNERS[group]:
            if unit != "tt-promotion.service":
                while busy(group):
                    check(time.time()<deadline,"waiting for in-flight work")
                    time.sleep(3)
            print("activating",unit,flush=True)
            run("systemctl","restart",unit)
            check(pid(unit)>1 and pid(unit)!=pids[unit],"PID did not change")
        if group=="youtube":
            for _ in range(30):
                if subprocess.call(["curl","-fs","--max-time","3","http://127.0.0.1:8787/api/ui/topbar"],stdout=subprocess.DEVNULL)==0:
                    break
                time.sleep(1)
            else:
                raise RuntimeError("API readiness failed")
            for i,item in order:
                if item["path"].endswith((".js",".html")):
                    install(i,item)
        if group=="social" and not revert:
            run("systemctl","enable","--now",TIMER)
            run("systemctl","start","--no-block","social-trends.service")
    finally:
        issues=[]
        for lane in LANES[group]:
            rc=subprocess.run(["python3","-B",HEALTH,"restore","--baseline",str(path(lane,"before")),"--wait-seconds","25",
                               "--output",str(path(lane,"after"))],capture_output=True)
            if rc.returncode or not json.loads(path(lane,"after").read_text()).get("ok"):
                issues.append(lane)
        check(not issues,"verify scheduler "+str(issues))
    verify(group,action)
    record(backup/(action+"-done.json"),dict(old=pids,new={u:pid(u) for u in OWNERS[group]}))

def verify(group,action):
    manifest=json.loads((BASE/("backup-"+group)/"manifest.json").read_text())
    for item in manifest:
        path=Path(item["path"])
        check((sha(path.read_bytes()) if path.exists() else None)==item["before" if action=="rollback" else "after"],"verify "+str(path))
    for unit in OWNERS[group]:
        check(pid(unit)>1 and run("systemctl","is-active",unit)=="active",unit)
    if group=="bridge":
        for _ in range(60):
            if "pid=%d,"%pid(LISTENER) in run("ss","-H","-ltnp","sport = :18851"):
                break
            time.sleep(.25)
        else:
            raise RuntimeError("RPC listen")
    print(group,action,"verified",len(manifest),{u:pid(u) for u in OWNERS[group]},flush=True)

if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("group",choices=list(OWNERS))
    p.add_argument("action",choices=["check","apply","verify","rollback"])
    args=p.parse_args()
    pin=(BASE/"commit").read_text().strip()
    check(len(pin)==40 and BASE==DISK/("social-trends-"+pin[:12]),"release path")
    if args.action=="check":
        ready(args.group)
    elif args.action=="verify":
        verify(args.group,"apply")
    else:
        switch(args.group,args.action)
