#!/usr/bin/env python3
"""Scoped SQ editor release from an exact GitHub archive. Never restore an old ledger."""
import argparse
from contextlib import closing, contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import time
import urllib.error
import urllib.request

BASE = 'be445ded76dac382e07d321532544dd04fde19d1'
LIVE = Path('/root/drama_material_service')
ROOT = Path('/mnt/data-disk/video-editing')
RELEASE = Path(__file__).resolve().parents[1]
GIT = '/root/codex_repos/ai-.git'
NGINX = Path('/etc/nginx/default.d/video-editing.conf')
UNIT = Path('/etc/systemd/system/video-editing-api.service')
API = UNIT.name
WORKER = 'video-editing-material-source.service'
SOURCE_GATE = Path('/etc/video-editing/material-source.disabled')
DB = ROOT/'state.sqlite3'
MAPPING = {LIVE/f'features/video_editing/{n}.py':f'features/video_editing/{n}.py'
           for n in ('social','routes','uploads','service','material_source')}
for filename in ('video_editing_api.py','video_editing_material_source_worker.py'):
    MAPPING[LIVE/'scripts'/filename]='scripts/'+filename
MAPPING[UNIT]='deploy/'+API
MAPPING[NGINX]='deploy/video-editing-nginx.conf'
for ext in ('css','js','html'):
    name='video-editing.'+ext
    for dst in (LIVE/'static',Path('/usr/share/nginx/html')):
        MAPPING[dst/name]='static/'+name


def run(*args):
    subprocess.run(args,check=True)


def require(ok,reason):
    if not ok:
        raise RuntimeError(reason)


def git_blob(ref,name):
    return subprocess.check_output(['git','--git-dir='+GIT,'show',ref+':'+name])


def sha(data):
    return hashlib.sha256(data).hexdigest()


def current(path):
    return sha(path.read_bytes()) if path.is_file() else None


def put(origin,target):
    temp = target.with_name('.'+target.name+'.sq-'+str(os.getpid()))
    try:
        shutil.copy2(origin,temp)
        os.replace(temp,target)
    finally:
        temp.unlink(missing_ok=True)


def plan():
    ref=RELEASE.name
    require(RELEASE.parent==ROOT/'releases' and re.fullmatch('[0-9a-f]{40}',ref),'bad_release')
    require(Path(__file__).read_bytes()==git_blob(ref,'scripts/deploy_video_editing_social.py'),'installer_drift')
    files={}
    for dst,name in MAPPING.items():
        data=git_blob(ref,name)
        require((RELEASE/name).read_bytes()==data,'archive_drift '+name)
        if name.endswith('.py'):
            compile(data,name,'exec')
        new=name in {'scripts/video_editing_api.py','features/video_editing/social.py','deploy/'+API}
        old=None if new else sha(git_blob(BASE,name))
        require(not dst.is_symlink() and current(dst)==old,'concurrent_change '+str(dst))
        files[str(dst)]={'old':old,'new':sha(data),'src':name}
    for dep in ['features/publishing_products.py','features/moboreels_library/macro_client.py',
                'features/moboreels_library/settings.py']:
        require(current(LIVE/dep)==sha(git_blob(ref,dep)),'catalog_reader_changed '+dep)
    return files


def backup(files):
    directory=ROOT/'backups'/('sq-social-'+RELEASE.name)
    directory.mkdir(mode=0o700)
    for dst,record in files.items():
        if record['old']:
            saved=directory/dst.lstrip('/')
            saved.parent.mkdir(parents=True,exist_ok=True)
            shutil.copy2(dst,saved)
            require(current(saved)==record['old'],'backup_drift '+dst)
    with closing(sqlite3.connect('file:'+str(DB)+'?mode=ro',uri=True)) as db:
        with closing(sqlite3.connect(directory/'state-snapshot.sqlite3')) as snap:
            db.backup(snap)
            require(snap.execute('PRAGMA quick_check').fetchone()[0]=='ok','snapshot_failed')
    (directory/'manifest.json').write_text(json.dumps(files,indent=2))
    print('backup',directory,flush=True)
    return directory


@contextmanager
def outbox_switch():
    created=False
    try:
        if not SOURCE_GATE.exists():
            SOURCE_GATE.touch(exist_ok=False)
            created=True
        with closing(sqlite3.connect('file:'+str(DB)+'?mode=ro',uri=True)) as db:
            pending=db.execute("SELECT COUNT(*) FROM ve_material_upload WHERE status IN ('copying','submitting','queued') "
                               "OR (status='unknown_outcome' AND json_extract(data,'$.submitted_at')>?)",
                               (int(time.time())-65,)).fetchone()[0]
            require(not pending,'active_outbox_request_preserved')
        yield
    finally:
        if created:
            SOURCE_GATE.unlink(missing_ok=True)


def reload_location():
    run('nginx','-t')
    run('systemctl','reload','nginx')


def check_api():
    # No credential is sent. Authentication must be required on the new listener.
    opener=urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for _ in range(40):
        try:
            with opener.open('http://127.0.0.1:18927/api/video-editing/social/intros',timeout=3):
                raise RuntimeError('anonymous_read_must_not_succeed')
        except urllib.error.HTTPError as exc:
            require(exc.code in (401,403) and exc.headers.get('X-Video-Editing')=='social-v1','auth_gate_failed')
            return
        except OSError:
            time.sleep(.5)
    raise RuntimeError('editor_api_unavailable')


def restore(directory,files):
    for dst,record in files.items():
        require(current(Path(dst)) in (record['old'],record['new']),'rollback_drift '+dst)
        if record['old']:
            require(current(directory/dst.lstrip('/'))==record['old'],'backup_drift '+dst)
    def revert(dst):
        if current(dst)==files[str(dst)]['old']:
            return
        if files[str(dst)]['old']:
            put(directory/str(dst).lstrip('/'),dst)
        else:
            dst.unlink(missing_ok=True)
    for dst,name in reversed(list(MAPPING.items())):
        if name.startswith('static/'):
            revert(dst)
    if current(NGINX)!=files[str(NGINX)]['old']:
        revert(NGINX)
        reload_location()
    if UNIT.exists():
        run('systemctl','disable','--now',API)
    for dst in MAPPING:
        revert(dst)
    run('systemctl','daemon-reload')
    run('systemctl','restart',WORKER)
    run('systemctl','is-active',WORKER)
    print('restored code only, all live ledgers retained')


def install(files,directory):
    def apply(dst):
        r=files[str(dst)]
        require(current(dst)==r['old'],'concurrent_change '+str(dst))
        put(RELEASE/r['src'],dst)
        require(current(dst)==r['new'],'install_drift '+str(dst))
    for dst,name in MAPPING.items():
        if dst!=NGINX and not name.startswith('static/'):
            apply(dst)
    run('systemctl','daemon-reload')
    run('systemctl','enable','--now',API)
    check_api()
    run('systemctl','restart',WORKER)
    run('systemctl','is-active',WORKER,API)
    apply(NGINX)
    reload_location()
    for dst,name in MAPPING.items():
        if name.startswith('static/'):
            apply(dst)
    print('activated',RELEASE.name,flush=True)


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('action',choices=['check','install','rollback'])
    args=parser.parse_args()
    with (ROOT/'deployment.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        if args.action=='rollback':
            directory=ROOT/'backups'/('sq-social-'+RELEASE.name)
            files=json.loads((directory/'manifest.json').read_text())
            with outbox_switch():
                restore(directory,files)
            return
        files=plan()
        run('systemctl','is-active',WORKER,'nginx')
        if args.action=='check':
            print('baseline matches',len(files),'files')
            return
        with outbox_switch():
            directory=backup(files)
            try:
                install(files,directory)
            except Exception:
                restore(directory,files)
                raise


if __name__=='__main__':
    main()
