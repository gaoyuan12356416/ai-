"""Install the Shorts renderer, rotating only registered publish children.

Use the same verified git archive on each node. 'roster' runs on CPU only.
Transfer its JSON to the named node as argv[3] for rotate and verify.
Apply one node at a time: check, install, rotate, verify. Rollback uses
rollback, rotate and verify, with fresh rosters. Extra assets stay inert.
"""
import argparse
from datetime import datetime, timezone, timedelta
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import signal
import sqlite3
import subprocess
import tempfile
import time

RELEASE = Path(__file__).resolve().parents[2]
BACKUP = RELEASE.parent/'node-backup'
EXECUTOR = Path('features/pipeline_dispatch/executors.py')
RENDER = Path('features/youtube_auto_publish/shorts_render.py')
NODES = ('cpu-main','hk-gpu','hk-gpu-02')
BEFORE = '35da9fea551bdcbc835b2d96ef0ecea9442bcf14404543933a0a3dd8f1ee48f0'


def require(ok, reason):
    if not ok:
        raise RuntimeError(reason)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def read(*args):
    return subprocess.check_output(list(map(str,args)),universal_newlines=True).strip()


def write(path, data):
    path.parent.mkdir(mode=0o755,parents=True,exist_ok=True)
    with tempfile.NamedTemporaryFile(delete=False, dir=str(path.parent)) as f:
        f.write(data)
        os.fchmod(f.fileno(),0o644)
        if path.exists():
            st = path.stat()
            os.fchown(f.fileno(),st.st_uid,st.st_gid)
            os.fchmod(f.fileno(),st.st_mode & 0o777)
    os.replace(f.name,str(path))


def roster(node):
    # No scheduler controls or credentials. Compare to /proc on the target
    # before asking the specific spawn children to retire.
    uri = 'file:/mnt/data-disk/pipeline-dispatch/dispatch.sqlite3?mode=ro'
    c = sqlite3.connect(uri,uri=True,timeout=4)
    try:
        since = (datetime.now(timezone.utc)-timedelta(seconds=120)).isoformat(timespec='milliseconds')
        rows = list(c.execute("""SELECT worker_id,pid FROM pipeline_worker
             WHERE node_id=? AND stage='publish' AND draining=0 AND last_seen_at>=? ORDER BY worker_id""",
             (node,since)))
        return dict(node=node,stamp=time.time(),workers=rows)
    finally:
        c.close()


def smoke(node, target):
    """Isolated local MP4, using this node's Python and FFmpeg, never its network."""
    module = target/RENDER
    spec = importlib.util.spec_from_file_location('shorts_render',str(module))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    used = []
    original = mod._run

    def trace(command, *args):
        result = original(command,*args)
        if '-c:a' in command:
            used.append(command[command.index('-c:a')+1])
            used.append(command[command.index('-movflags')+3])
        return result

    mod._run = trace
    ff, fp = os.environ['PIPELINE_FFMPEG_BIN'],os.environ['PIPELINE_FFPROBE_BIN']
    gpu = node != 'cpu-main'
    with tempfile.TemporaryDirectory(dir=str(RELEASE.parent)) as td:
        src, dst = Path(td)/'synthetic.mp4', Path(td)/'rendered.mp4'
        read(ff,'-v','error','-f','lavfi','-i','color=c=0x384654:s=360x640:r=24:d=4',
             '-f','lavfi','-i','anullsrc=r=44100:cl=stereo','-t','4','-c:v','libx264','-threads','2',
             '-c:a','aac',src)
        mod.render(src,dst,code='Y7K2',language='ko',backend='gpu' if gpu else 'cpu',heartbeat=lambda:None)
        metrics = mod.probe(dst)
        require(used==['aac','h264_nvenc' if gpu else 'libx264'],'Unexpected encoder or fallback')
        require(metrics['width']==720 and metrics['height']==1280 and
                13760 <= metrics['duration_ms'] <= 13840,'Invalid smoke output')
        read(ff,'-v','error','-xerror','-threads','2','-i',dst,'-f','null','-')
        return dict(node=node,encoders=used,metrics=metrics,ffmpeg=read(fp,'-version').splitlines()[0][:48])


def part(data):
    cut = b'    def youtube_publish('
    require(data.count(cut)==1,'Unexpected executor structure')
    a=data.index(cut)
    b=data.index(b'    @staticmethod',a)
    return data[a:b]


def patch(data):
    old = part(data)
    new = part((RELEASE/EXECUTOR).read_bytes())
    require(digest(old)==BEFORE and b'shorts_180_v1' in new,'YouTube method drift')
    require(data.count(old)==1,'Ambiguous YouTube hook')
    staged = data.replace(old,new)
    compile(staged,str(EXECUTOR),'exec')
    return staged


def target_for(node):
    unit='pipeline-node-'+node+'.service'
    def prop(key):
        return read('systemctl','show',unit,'-p',key,'--value')
    pid=int(prop('MainPID'))
    target=Path(prop('WorkingDirectory'))
    require(pid>1 and prop('ActiveState')=='active' and target.is_absolute(),'Worker parent not running')
    require(Path('/proc/%s/cwd'%pid).resolve()==target.resolve(),'Node target mismatch')
    return pid,target


def smoke_active(node,pid,target):
    proc=Path('/proc/%s'%pid)
    wanted={b'PATH',b'LD_LIBRARY_PATH',b'PIPELINE_FFMPEG_BIN',b'PIPELINE_FFPROBE_BIN',
            b'NVIDIA_VISIBLE_DEVICES',b'CUDA_VISIBLE_DEVICES'}
    env={k.decode():v.decode() for k,v in (x.split(b'=',1) for x in (proc/'environ').read_bytes().split(b'\0')
                                         if b'=' in x) if k in wanted}
    python=(proc/'cmdline').read_bytes().split(b'\0')[0].decode()
    return subprocess.check_output([python,'-B',str(Path(__file__).resolve()),node,'smoke',str(target)],
                                  cwd=str(target),env=env,universal_newlines=True,timeout=180).strip()


def assets():
    paths=[RELEASE/RENDER,*sorted((RELEASE/RENDER.parent/'shorts_assets').glob('*'))]
    require(len(paths)==26 and all(p.is_file() for p in paths),'Renderer assets are incomplete')
    return {str(p.relative_to(RELEASE)):digest(p.read_bytes()) for p in paths}


def new_files(target,files):
    for name,expected in files.items():
        p=target/name
        require(not p.is_symlink() and (not p.exists() or digest(p.read_bytes())==expected),
                'Unrelated file at '+name)


def install(node,pid,target,current,action):
    staged = patch(current)
    files = assets()
    new_files(target,files)
    if action=='check':
        print(smoke_active(node,pid,RELEASE))
        print(node,'checked',pid,digest(current),digest(staged))
        return
    require(not BACKUP.exists(),'Deployment already has a backup')
    BACKUP.mkdir(mode=0o700)
    write(BACKUP/'executors.py',current)
    record = dict(target=str(target),node=node,pid=pid,before=digest(current),after=digest(staged),files=files)
    write(BACKUP/'manifest.json',json.dumps(record,indent=2).encode())
    for name,expected in files.items():
        data=(RELEASE/name).read_bytes()
        require(digest(data)==expected,'Source drift')
        if not (target/name).exists():
            write(target/name,data)
        require(digest((target/name).read_bytes())==expected,'Installation mismatch')
    switch(node,pid,target,current,staged,'install')


def switch(node,pid,target,current,staged,action):
    require(target_for(node)==(pid,target) and (target/EXECUTOR).read_bytes()==current,'Activation race')
    write(target/EXECUTOR,staged)
    require((target/EXECUTOR).read_bytes()==staged,'Executor readback failed')
    write(BACKUP/'activation.json',json.dumps(dict(sha=digest(staged),action=action,pid=pid)).encode())
    print(node,action,pid,digest(staged))


def live_child(pid,parent):
    proc=Path('/proc/%s'%pid)
    try:
        info=dict(s.split(':',1) for s in (proc/'status').read_text().splitlines() if ':' in s)
        return (int(info['PPid'])==parent and b'multiprocessing.spawn' in (proc/'cmdline').read_bytes()
                and bool(int(info['SigCgt'],16) & (1<<(signal.SIGTERM-1))))
    except (FileNotFoundError,ProcessLookupError):
        return False


def rotate(node, parent, target, current, action, arg):
    active=json.loads((BACKUP/'activation.json').read_text())
    require(active['sha']==digest(current) and parent==active['pid'],'Worker changed since activation')
    roster_data=json.loads(arg)
    require(roster_data['node']==node and abs(time.time()-roster_data['stamp'])<90,'Stale worker list')
    workers=roster_data['workers']
    require(workers and all(re.fullmatch(node+'-publish-[0-9]+-[0-9a-f]{8}',name)
                            and type(p) is int and p>1 for name,p in workers),'Expected publish workers')
    pids=[p for name,p in workers]
    require(len(set(pids))==len(pids) and all(live_child(p,parent) for p in pids),'Child changed')
    rotation=BACKUP/(active['action']+'-rotation.json')
    if action=='rotate':
        require(not rotation.exists(),'Rotation was already requested')
        worker=(target/'features/pipeline_dispatch/worker.py').read_text()
        require('get_context("spawn")' in worker and 'signal.signal(sig, lambda *_: stopping.set())' in worker
                and 'while not stopping.is_set()' in worker,'Node does not support graceful retirement')
        write(rotation,json.dumps(roster_data).encode())
        # Their handler sets the stop event. execute_claim and receipt flush
        # finish normally before these children leave the parent spawn pool.
        for p in pids:
            if live_child(p,parent):
                os.kill(p,signal.SIGTERM)
        print(node,'draining publish workers only',pids)
    else:
        old=[p for name,p in json.loads(rotation.read_text())['workers']]
        require(not set(pids).intersection(old) and not any(live_child(p,parent) for p in old),
                'Previous workers are still draining')
        require(len(pids)==len(old),'Check current target capacity and child heartbeats')
        if active['action']=='install':
            require(part(current)==part((RELEASE/EXECUTOR).read_bytes()),'YouTube hook mismatch')
            for filename,expected in assets().items():
                require(digest((target/filename).read_bytes())==expected,'Runtime asset changed')
            print(smoke_active(node,parent,target))
        write(BACKUP/(active['action']+'-verified.json'),json.dumps(roster_data).encode())
        print(node,'active',active['action'],parent,pids)


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('node',choices=NODES)
    parser.add_argument('action',choices=('roster','smoke','check','install','rotate','verify','rollback'))
    parser.add_argument('arg',nargs='?')
    args=parser.parse_args()
    node,action=args.node,args.action
    if action=='roster':
        print(json.dumps(roster(node),separators=(',',':')))
        return
    if action=='smoke':
        print(json.dumps(smoke(node,Path(args.arg))))
        return
    pid,target=target_for(node)
    current=(target/EXECUTOR).read_bytes()
    if action in ('check','install'):
        install(node,pid,target,current,action)
    elif action=='rollback':
        record=json.loads((BACKUP/'manifest.json').read_text())
        saved=(BACKUP/'executors.py').read_bytes()
        require(record['target']==str(target) and record['node']==node and digest(current)==record['after']
                and digest(saved)==record['before'],'Rollback files changed')
        switch(node,pid,target,current,saved,'rollback')
    else:
        rotate(node,pid,target,current,action,args.arg)


if __name__=='__main__':
    main()
