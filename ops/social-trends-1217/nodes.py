"""Deploy only the optional Shorts metadata path. Keep each live executor's unrelated changes."""
import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import signal
import sys
from unittest.mock import Mock

ROOT=Path(__file__).resolve().parents[2]
STAGE=ROOT.parent
spec=importlib.util.spec_from_file_location("shorts_nodes",ROOT/"ops/youtube-shorts-guide-1216/deploy.py")
guide=importlib.util.module_from_spec(spec)
spec.loader.exec_module(guide)
v1,require,write,BACKUP=guide.v1,guide.require,guide.write,guide.BACKUP
API=Path("features/drama_synthesis/youtube.py")
EXEC=guide.EXEC

def git_id(data):
    return hashlib.sha1(b"blob %d\0"%len(data)+data).hexdigest()

def candidate(target):
    ex,api=(target/EXEC).read_bytes(),(target/API).read_bytes()
    require(git_id(ex) in ("f687af48a1fa8042409d84749e055464cc4261b9","8f7adea1149a684966df1c3f6ac65ad140b69092"),"Executor drift")
    require(git_id(api)=="7346a3acfa8bbf03c11ccaf4f065650f499100dd","Client drift")
    src=(ROOT/EXEC).read_bytes()
    start=b'                    with context.operation("youtube_begin_resumable", {'
    updated=b'                    metadata = {"title": request["title"], "description": request["description"], "size": artifact["size"]'
    end=b'                    self._validate_youtube_session(session_uri)'
    require(ex.count(start)==1 and src.count(updated)==1,"Check upload hook")
    merged=ex[:ex.index(start)]+src[src.index(updated):src.index(end,src.index(updated))]+ex[ex.index(end,ex.index(start)):]
    return {API:(ROOT/API).read_bytes(),EXEC:merged}

def smoke(target, staged):
    for rel,data in staged.items():
        compile(data,str(target/rel),"exec")
    sys.path.insert(0,str(target))
    spec=importlib.util.spec_from_file_location("features.drama_synthesis.tag_probe",ROOT/API)
    mod=importlib.util.module_from_spec(spec)
    sys.modules[spec.name]=mod
    spec.loader.exec_module(mod)
    session=Mock()
    session.post.return_value=Mock(status_code=200,headers={"Location":"https://example.invalid/test"})
    client=mod.YouTubeHTTPClient(session_factory=lambda:session)
    tags=["dramas cortos","fantasía medieval"]
    for extra in ({"tags":tags},{}):
        client.begin_resumable("fixture",title="title",description="fixture",size=4,**extra)
        require(session.post.call_args[1]["json"]["snippet"]==dict(title="title",description="fixture",**extra),"request mismatch")

def run(node, action, commit, payload):
    if action=="roster":
        return guide.roster(node)
    require(re.fullmatch('[0-9a-f]{40}',commit) and (STAGE/"github-commit").read_text().strip()==commit,"Wrong commit")
    parent,target=v1.target_for(node)
    require(guide.digest((target/EXEC.with_name("worker.py")).read_bytes()) in guide.WORKER_HASHES,"Unrecognized worker")
    if action=="check":
        staged=candidate(target)
        smoke(target,staged)
        result=dict(state="checked",parent=parent,commit=commit,target=str(target),node=node,
                    after={str(k):git_id(v) for k,v in staged.items()},
                    before={str(k):git_id((target/k).read_bytes()) for k in staged})
        write(STAGE/"checked.json",json.dumps(result).encode())
        return result
    data=json.loads((STAGE/"checked.json").read_text())
    require((commit,parent,str(target),node)==(data["commit"],data["parent"],data["target"],data["node"]),"Worker changed")
    live=guide.participants(node,parent,payload)
    if not live:
        return dict(state="wait")
    if action in ("install","rollback"):
        if action=="install":
            new=candidate(target)
            BACKUP.mkdir(mode=0o700,exist_ok=False)
            for rel in new:
                write(BACKUP/rel.name,(target/rel).read_bytes())
        else:
            new={k:(BACKUP/k.name).read_bytes() for k in (EXEC,API)}
        after,before=("after","before") if action=="install" else ("before","after")
        for rel,content in new.items():
            require(git_id((target/rel).read_bytes())==data[before][str(rel)] and
                    git_id(content)==data[after][str(rel)] and git_id((BACKUP/rel.name).read_bytes())==data["before"][str(rel)],"File changed")
        for rel,content in new.items():
            write(target/rel,content)
        guide.save("activation.json",dict(phase=action,parent=parent,before=list(live.values()),signaled=[]))
    activation=guide.state("activation.json")
    phase=activation["phase"]
    require(activation["parent"]==parent,"Parent changed")
    for rel in (EXEC,API):
        require(git_id((target/rel).read_bytes())==data["after" if phase=="install" else "before"][str(rel)],"File drift")
    old={pid for _,pid,_ in activation["before"] if v1.live_child(pid,parent)}
    if not old:
        if phase=="install":
            smoke(target,{k:(target/k).read_bytes() for k in (EXEC,API)})
        result=dict(state="verified",phase=phase,parent=parent,node=node,workers=[pid for _,pid,_ in live.values()],commit=commit)
        guide.save(phase+"-verified.json",result)
        return result
    sent=set(activation["signaled"])
    room=max(0,len(live)//2-len(old&sent))
    # This supervisor spawns children with SIGTERM -> stop after claim/receipt flush.
    for pid in [p for _,p,idle in live.values() if idle and p in old-sent][:room]:
        if v1.live_child(pid,parent):
            os.kill(pid,signal.SIGTERM)
            activation["signaled"].append(pid)
    guide.save("activation.json",activation)
    return dict(state="rotating",old=len(old),phase=phase)

if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("node",choices=v1.NODES)
    parser.add_argument("action",choices=("roster","check","install","rollback","tick"))
    parser.add_argument("commit",nargs="?")
    parser.add_argument("payload",nargs="?",type=json.loads)
    print(json.dumps(run(**vars(parser.parse_args()))))
