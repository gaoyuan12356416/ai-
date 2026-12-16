"""Finish the API rollout after a concurrent, independently deployed navigation change.

Create a complete rollback manifest retaining the newer pre-switch HTML. The
API and its install receipts are read-only here. Only JS and HTML need switching.
"""
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess

import deploy

ui = deploy.installer
ROOT = deploy.REPO
BACKUP = ROOT.parent / 'backup'
API_VERSION = '56938fcdb1bdd86a7b6d4e3f2569307f7fb1a7bc'
PRIOR = Path('/mnt/data-disk/user-admin-20261216-56938fcd/backup')
NAV_INDEX = '2bfb577de059045f617803a7c07077ec2dde8f15114afcba11802c78571746ef'


def require(test, reason):
    if not test:
        raise RuntimeError(reason)


def check_entries():
    previous = json.loads((PRIOR / 'manifest.json').read_text())
    require(previous['phase'] == 'apply_api_active' and previous['commit'] == API_VERSION, 'Unexpected API stage')
    for lane in ui.LANES:
        require(json.loads((PRIOR / ('apply-after-' + lane + '.json')).read_text())['ok'], 'Check schedulers')
    entries = previous['entries']
    for e in entries:
        path, source = Path(e['target']), e['source']
        require(path == ui.MAIN / source or (source.startswith('static/') and path == ui.WEB / path.name),
                'Unexpected path')
        if source == 'static/index.html':
            e['before'] = NAV_INDEX
            e['current'] = NAV_INDEX
        else:
            e['current'] = e['after']
        require(not path.is_symlink() and ui.sha(path) == e['current'], 'Concurrent change: ' + str(path))
        blob = subprocess.check_output(['git', 'show', 'HEAD:' + source])
        e['after'] = hashlib.sha256(blob).hexdigest()
        require(ui.sha(ROOT / source) == e['after'], 'Git source mismatch')
        if e['current'] != e['after']:
            require(source in ('static/index.html', 'static/admin-users.js'), 'Unexpected change')
    for name in ['quick-nav.js', 'ui-topbar.css']:
        for folder in [ui.MAIN/'static', ui.WEB]:
            require(ui.sha(folder/name) == ui.sha(ROOT/'static'/name), 'Shared asset drift: '+name)
    return entries


def finish(action):
    release = ui.run('git', 'rev-parse', 'HEAD')
    require(ui.run('findmnt','-n','-o','UUID','/mnt/data-disk') == '3e8ac4e8-7770-456d-9e89-2ec5dd405fa8'
            and ROOT.is_relative_to(Path('/mnt/data-disk')), 'Missing release disk')
    if action == 'rollback':
        deploy.check()
        ui.main(restart_worker=False)
        return
    manifest = BACKUP / 'manifest.json'
    if action == 'verify':
        record = json.loads(manifest.read_text())
        require(record['commit'] == release, 'Wrong checkout')
    else:
        require(ui.run('git','rev-parse','FETCH_HEAD') == release, 'Unexpected checkout')
        ui.run('node','--check',ROOT/'static/admin-users.js')
        entries = check_entries()
        pid = ui.run('systemctl','show',ui.API,'-p','MainPID','--value')
        require(int(pid)>1 and ui.run('systemctl','is-active',ui.API)=='active','API not ready')
        require(not BACKUP.exists(), 'Use a fresh directory')
        if action == 'check':
            print('Verified API and current navigation',release)
            return
        BACKUP.mkdir(mode=0o700)
        for i, e in enumerate(entries):
            if e['before']:
                old = PRIOR/e['backup'] if e['source']=='app.py' else Path(e['target'])
                shutil.copy2(old, BACKUP/e['backup'])
                require(ui.sha(BACKUP/e['backup'])==e['before'], 'Backup mismatch')
            if e['current'] != e['after']:
                shutil.copy2(e['target'], BACKUP/('stage-'+str(i)))
        record = dict(commit=release, api_commit=API_VERSION, entries=entries, pid=pid, phase='backed_up')
        manifest.write_text(json.dumps(record, indent=2))
        for e in entries:
            if e['current'] == e['after']:
                continue
            path = Path(e['target'])
            require(ui.sha(path)==e['current'], 'Concurrent change: '+str(path))
            ui.atomic(path, (ROOT/e['source']).read_bytes(), path)
        require(ui.run('systemctl','show',ui.API,'-p','MainPID','--value')==pid, 'Unexpected API change')
    for e in record['entries']:
        require(ui.sha(Path(e['target']))==e['after'], 'Check live '+e['source'])
        if e['before']:
            require(ui.sha(BACKUP/e['backup'])==e['before'], 'Check backup '+e['source'])
    if action == 'apply':
        record['phase']='apply_verified'
        backup_tmp=BACKUP/'manifest.tmp'
        backup_tmp.write_text(json.dumps(record,indent=2))
        backup_tmp.replace(manifest)
    print(action,release,record['phase'],'verified',len(record['entries']),'targets, backup',BACKUP)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=('check','apply','verify','rollback'))
    args = parser.parse_args()
    fd = os.open(ROOT.parent, os.O_RDONLY)
    try:
        fcntl.flock(fd,fcntl.LOCK_EX | fcntl.LOCK_NB)
        finish(args.action)
    finally:
        os.close(fd)
