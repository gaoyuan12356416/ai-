"""Apply only the Shorts changes to the selected YouTube RPC service."""
import argparse
import fcntl
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import time

REPO = Path(__file__).resolve().parents[2]
STAGE = REPO.parent
FILE = 'features/pipeline_dispatch/youtube_native.py'
BASE = 'a08cffe2b49648577c8e2df95f925753a647b4b9'
DISPATCH = Path('/mnt/data-disk/pipeline-dispatch')
BUNDLE = DISPATCH/'youtube-final-source-7f4abe2d'
LIVE = BUNDLE/FILE
UNIT = 'pipeline-youtube-comment-readback.service'
BEFORE = '89eb69ed66720a20f3f51a31edc47c61ba04f759fe887376d946279f77f153d1'
AFTER = 'ecfe6e385aa13c37a68e84418bd18b74e61f2f0d87a9199ac59ed90591b87673'
BACKUP = STAGE/'backup'
OLD = BACKUP/'before.py'
spec = importlib.util.spec_from_file_location('deploy_pool', REPO/'ops/youtube-channel-pool-20261214/deploy.py')
deploy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(deploy)
run, sha = deploy.run, deploy.sha


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def inspect_service():
    routes = json.loads(Path('/etc/pipeline-coordinator.json').read_text())['drivers']
    for family in ('preparation', 'publish'):
        require([int(d['port']) for d in routes if d['channel']=='youtube' and family in d['families']] == [18851],
                'Routing changed')
    require(LIVE.resolve() == LIVE and LIVE.is_file(), 'Check live path')
    pid = run('systemctl','show',UNIT,'-p','MainPID','--value')
    require(pid.isdigit() and int(pid)>1 and run('systemctl','is-active',UNIT)=='active','Bridge inactive')
    args = Path('/proc',pid,'cmdline').read_bytes().decode().split('\0')
    require(args[args.index('--dispatch-root')+1] == str(BUNDLE) and
            args[args.index('--runtime-root')+1] == str(deploy.MAIN), 'Check RPC roots')
    require('pid='+pid+',' in run('ss','-H','-ltnp','sport = :18851'), 'Wrong RPC listener')
    return pid


def candidate():
    # Keep the listener's newer readback, isolation and authorization changes.
    # Use blobs from the pinned release only. Refuse any unexpected merge.
    with tempfile.TemporaryDirectory(dir=STAGE) as tmp:
        base, source = Path(tmp)/'base', Path(tmp)/'shorts'
        for path, rev in ((base,BASE),(source,'HEAD')):
            path.write_bytes(subprocess.check_output(['git','-C',str(REPO),'show',rev+':'+FILE]))
        data = subprocess.check_output(['git','merge-file','-p',LIVE,base,source])
    require(hashlib.sha256(data).hexdigest()==AFTER,'Different merge result')
    compile(data,str(LIVE),'exec')
    return data


def busy():
    db = sqlite3.connect((DISPATCH/'dispatch.sqlite3').as_uri()+'?mode=ro',uri=True,timeout=5)
    try:
        db.execute('PRAGMA query_only=ON')
        return db.execute("""SELECT count(*) FROM pipeline_job WHERE channel='youtube' AND
                      status NOT IN ('completed','published','archived','failed','cancelled','ready','unknown')""").fetchone()[0]
    finally:
        db.close()


def verify(action, expected):
    pid = inspect_service()
    require(sha(LIVE)==expected and sha(OLD)==BEFORE,'Unexpected code or backup')
    require(pid != (BACKUP/(action+'-pid')).read_text(),'Old process')
    require(json.loads((BACKUP/(action+'-after.json')).read_text())['ok'],'Check YouTube scheduler')
    print(action,UNIT,pid,sha(LIVE),BACKUP,'ok',flush=True)


def main(action, commit):
    require(run('git','-C',REPO,'rev-parse','HEAD')==commit and
            STAGE == Path('/mnt/data-disk/yt-shorts-bridge-1216-'+commit[:12]), 'Check release')
    if action=='verify':
        return verify('rollback' if (BACKUP/'rollback-after.json').exists() else 'apply',
                      BEFORE if (BACKUP/'rollback-after.json').exists() else AFTER)
    before, after = (AFTER,BEFORE) if action=='rollback' else (BEFORE,AFTER)
    pid = inspect_service()
    require(sha(LIVE)==before,'Live baseline changed')
    if action=='rollback':
        require(sha(OLD)==BEFORE,'Backup changed')
        data = OLD.read_bytes()
    else:
        data = candidate()
    print('preflight',pid,after,'active',busy(),flush=True)
    if action=='check':
        return
    until = time.monotonic()+900
    while busy():
        require(time.monotonic()<until,'No idle window')
        time.sleep(3)
    if action=='apply':
        BACKUP.mkdir(mode=0o700,exist_ok=True)
        OLD.write_bytes(LIVE.read_bytes())
    require(sha(OLD)==BEFORE,'Check backup')
    snapshot = BACKUP/(action+'-before.json')
    run('python3',deploy.HEALTH,'snapshot','--lane','youtube','--output',snapshot)
    require(inspect_service()==pid and sha(LIVE)==before and not busy(),'State changed during preflight')
    (BACKUP/(action+'-pid')).write_text(pid)
    deploy.atomic(LIVE,data,LIVE)
    try:
        run('systemctl','restart',UNIT)
        for _ in range(40):
            if 'pid=' in run('ss','-H','-ltnp','sport = :18851'):
                break
            time.sleep(0.25)
        inspect_service()
    finally:
        run('python3',deploy.HEALTH,'restore','--baseline',snapshot,'--wait-seconds','25',
            '--output',BACKUP/(action+'-after.json'))
    verify(action, after)


if __name__=='__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('action',choices=('check','apply','verify','rollback'))
    parser.add_argument('commit')
    args = parser.parse_args()
    fd = os.open(STAGE,os.O_RDONLY)
    fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
    main(args.action, args.commit)
