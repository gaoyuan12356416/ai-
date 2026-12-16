"""GitHub-pinned API-only Shorts activation with the shared graceful drain and scheduler checks."""
import argparse
import fcntl
import importlib.util
import json
import os
from pathlib import Path
import sys


ROOT = Path(__file__).resolve().parents[2]
BASE = '2f9e8b129cda8a37763c42add87d1033e7416371'
spec = importlib.util.spec_from_file_location('pool', ROOT/'ops/youtube-shorts-pool-1216/deploy.py')
pool = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pool)
pool.BASE = pool.shorts.guide.BASE = pool.ui.BASE = BASE
pool.MODULES = [pool.PACKAGE+'shorts_routes.py']
pool.TOOLS.append(Path(__file__).resolve().relative_to(ROOT).as_posix())
owner, require = pool.owner, pool.require


def verify(commit):
    report = json.loads(pool.MANIFEST.read_text())
    require(report['commit']==commit and report['phase'] in ('apply_verified','rollback_verified'), 'Incomplete activation')
    action = report['phase'].split('_')[0]
    for entry in report['entries']:
        expected = entry['after' if action=='apply' else 'before']
        require(pool.sha(Path(entry['target']))==expected and
                pool.sha(pool.BACKUP/entry['backup'])==entry['before'], 'Drift: '+entry['target'])
    before, after = [report[action+'-'+part+'-pids'] for part in ('before','after')]
    require(before[owner.API]!=after[owner.API] and before[owner.WORKER]==after[owner.WORKER], 'Check activation scope')
    for unit,pid in after.items():
        require(pool.property_of(unit,'ActiveState')=='active' and
                pool.property_of(unit,'MainPID')==pid, 'Check service '+unit)
    for lane in owner.LANES:
        require(json.loads((pool.BACKUP/(action+'-after-'+lane+'.json')).read_text())['ok'], 'Check lane '+lane)
    require(not pool.drain()['held'], 'API drain not released')
    pool.endpoints()
    pool.endpoints(public=True)
    print(json.dumps(dict(phase=report['phase'],commit=commit,pids=after,files=len(report['entries']),
                          activity=pool.activity(),backup=str(pool.BACKUP))),flush=True)


def main(action, commit):
    if action=='status':
        print(json.dumps(pool.status()))
        return
    pool.prepare(action,commit)
    if action=='verify':
        verify(commit)
        return
    require(not pool.drain()['held'], 'Another API switch is running')
    require(pool.property_of(owner.API,'TimeoutStopUSec')=='infinity' and
            pool.DRAIN+' stop' in pool.property_of(owner.API,'ExecStop') and
            pool.DRAIN+' start' in pool.property_of(owner.API,'ExecStartPost'), 'Check API graceful stop')
    if action!='rollback':
        require(not pool.BACKUP.exists(),'Use a fresh checkout')
        pool.endpoints()
    sys.argv = [sys.argv[0],action]
    owner.main(restart_worker=False)
    if action!='check':
        verify(commit)


if __name__=='__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('action',choices=('check','apply','rollback','status','verify'))
    parser.add_argument('commit')
    args = parser.parse_args()
    if args.action in ('apply','rollback'):
        fd = os.open(ROOT.parent,os.O_RDONLY)
        fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
    main(args.action,args.commit)
