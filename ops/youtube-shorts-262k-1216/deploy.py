"""Install the Shorts preparation fixes on the existing planner only."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import shutil
import time
import urllib.request
import importlib.util

ROOT=Path(__file__).resolve().parents[2]
FOLDER=ROOT.parent
BASE='687aa6a611fc0916866b595bb4fa561ccd0a3b68'
spec=importlib.util.spec_from_file_location('pool',ROOT/'ops/youtube-shorts-pool-1216/deploy.py')
pool=importlib.util.module_from_spec(spec)
spec.loader.exec_module(pool)
owner,require,run,sha=pool.owner,pool.require,pool.run,pool.sha
bridge=pool.load('bridge','ops/youtube-shorts-background-1216/bridge.py')
pool.BASE=pool.shorts.guide.BASE=BASE
pool.shorts.NEW=[pool.PACKAGE+'shorts_preflight.py']
pool.shorts.FILES=pool.shorts.NEW+[pool.PACKAGE+'shorts_'+x+'.py' for x in ('copy','worker')]
BACKUP=pool.BACKUP


def checked(action,commit):
    require(run('findmnt','-n','-o','UUID','/mnt/data-disk')==pool.ui.UUID
            and FOLDER==Path('/mnt/data-disk/yt-shorts-copy-1216-'+commit[:12]),'Check data volume')
    require(shutil.disk_usage(FOLDER).free>128*1024**2,'Check space')
    require(pool.ui.git('remote','get-url','origin').decode().strip()==pool.ui.ORIGIN
            and run('git','-C',ROOT,'rev-parse','HEAD')==commit
            and run('git','-C',ROOT,'rev-parse','FETCH_HEAD')==commit
            and not run('git','-C',ROOT,'diff','--name-only','HEAD'),'Check pinned source')
    pool.flags()
    if action!='rollback':
        require(bridge.sha(bridge.LIVE)==bridge.AFTER,'Check routed Shorts bridge')
        bridge.inspect_service()
        with urllib.request.urlopen('http://127.0.0.1:18851/health',timeout=5) as r:
            require(json.load(r)['ok'],'Check bridge readiness')
    require(not pool.drain()['held'],'Wait for API switch')
    require(pool.property_of(owner.WORKER,'ActiveState')=='active','Planner is inactive')
    pool.endpoints()


def verify(action):
    manifest=json.loads(pool.MANIFEST.read_text())
    for e in manifest['entries']:
        require(sha(Path(e['target']))==e['before' if action=='rollback' else 'after'],'Activation drift')
        if e['before']:
            require(sha(BACKUP/e['backup'])==e['before'],'Backup drift')
    pool.flags()
    pid=pool.property_of(owner.WORKER,'MainPID')
    require(pool.property_of(owner.WORKER,'ActiveState')=='active' and pid!='0' and
            pid!=manifest[action+'_pid'],'Planner restart failed')
    require(json.loads((BACKUP/(action+'-after.json')).read_text())['ok'],'Unhealthy YouTube lane')
    pool.endpoints()
    print(action,'verified',pid,manifest['commit'],str(BACKUP),pool.activity(),flush=True)


def main(action,commit):
    checked(action,commit)
    if action=='verify':
        return verify('rollback' if (BACKUP/'rollback-after.json').exists() else 'apply')
    rollback=action=='rollback'
    if rollback:
        data=json.loads(pool.MANIFEST.read_text())
        require(data['commit']==commit,'Wrong rollback source')
    else:
        require(not BACKUP.exists(),'Already applied')
        data=dict(commit=commit,entries=pool.shorts.entries())
    print('preflight',pool.quiet(wait=True),flush=True)
    if action=='check':
        return
    if not rollback:
        BACKUP.mkdir(mode=0o700)
        for entry in data['entries']:
            if entry['before']:
                entry['backup']=Path(entry['target']).name
                shutil.copy2(entry['target'],BACKUP/entry['backup'])
                require(sha(BACKUP/entry['backup'])==entry['before'],'Backup mismatch')
    data[action+'_pid']=pool.property_of(owner.WORKER,'MainPID')
    tmp=BACKUP/'manifest.tmp'
    tmp.write_text(json.dumps(data,indent=2))
    tmp.replace(pool.MANIFEST)
    snapshot=BACKUP/(action+'-before.json')
    run('python3','-B',owner.HEALTH,'snapshot','--lane','youtube','--output',snapshot)
    try:
        pool.quiet()
        for e in (reversed(data['entries']) if rollback else data['entries']):
            target=Path(e['target'])
            old,new=(e['after'],e['before']) if rollback else (e['before'],e['after'])
            if sha(target)==new:
                continue
            require(not target.is_symlink() and sha(target)==old,'Unexpected runtime change')
            if new is None:
                target.unlink()
            else:
                src=BACKUP/e['backup'] if rollback else ROOT/e['source']
                require(sha(src)==new,'Source drift')
                owner.atomic(target,src.read_bytes(),target if target.exists() else src)
            require(sha(target)==new,'Install mismatch')
        pool.guarded_run('systemctl','restart',owner.WORKER)
        for _ in range(30):
            if pool.LATEST.exists() and pool.LATEST.stat().st_mtime>=snapshot.stat().st_mtime:
                require(json.loads(pool.LATEST.read_text())['ok'],'Scheduler startup check failed')
                break
            time.sleep(1)
        else:
            raise RuntimeError('Missing planner startup check')
    finally:
        run('python3','-B',owner.HEALTH,'restore','--baseline',snapshot,'--wait-seconds','25',
            '--output',BACKUP/(action+'-after.json'))
    verify(action)


if __name__=='__main__':
    p=argparse.ArgumentParser()
    p.add_argument('action',choices=('check','apply','rollback','verify'))
    p.add_argument('commit')
    args=p.parse_args()
    fd=os.open(FOLDER,os.O_RDONLY)
    fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
    main(args.action,args.commit)
