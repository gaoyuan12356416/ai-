"""Stage the exact Git changes over the installed X Tag runtime; preserve live ledgers."""
import argparse
from contextlib import closing, contextmanager, ExitStack
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import time
from urllib.request import urlopen

SOURCE = Path(__file__).resolve().parents[2]
ROOT = SOURCE.parent
LINK = Path('/opt/x-tag-publisher/current')
RELEASE = ROOT / 'release'
MANIFEST = ROOT / 'manifest.json'
CODE = ('features/x_tag_publish/submissions.py', 'features/x_tag_publish/gateway.py',
        'features/x_auto_posts/receipt_reconciliation.py', 'features/x_tag_publish/receipt_settlement.py')
STATIC = ('candidate-pool-publish.js', 'x-tag-auto-publish-runs.js',
          'x-tag-auto-publish-runs.html', 'x-tag-auto-publish-templates.html')
WEB = (Path('/usr/share/nginx/html'), Path('/root/drama_material_service/static'))
BASELINE = 'c01f7959'
DRAIN = Path('/opt/x-upload-continuity/current/scripts/pipeline_service_drain.py')
TAG_UNIT = 'x-tag-post.service'
DRAIN_DIR = Path('/run/pipeline-service-drain')
DISPATCH_DB = Path('/mnt/data-disk/pipeline-dispatch/dispatch.sqlite3')


def call(*args):
    return subprocess.check_output(list(map(str, args)), text=True).strip()


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def baseline(relative, active):
    previous = subprocess.check_output(['git','-C',str(SOURCE),'show',BASELINE+':'+relative])
    if previous != active.read_bytes():
        raise RuntimeError('Live baseline differs: '+str(active))


def install(source, target):
    temp = target.with_name('.'+target.name+'.x-tag-async-'+str(os.getpid()))
    shutil.copyfile(source, temp)
    if target.exists():
        stat = target.stat()
        os.chown(temp, stat.st_uid, stat.st_gid)
        os.chmod(temp, stat.st_mode & 0o777)
    else:
        os.chmod(temp, 0o644)
    os.replace(temp, target)


def stage():
    old = LINK.resolve(strict=True)
    if MANIFEST.exists() or RELEASE.exists():
        raise RuntimeError('Release already staged')
    for rel in CODE:
        if rel.endswith('/submissions.py'):
            if (old / rel).exists():
                raise RuntimeError('Submission module already installed')
        else:
            baseline(rel, old / rel)
    call('cp','-a',old,RELEASE)
    for rel in CODE:
        install(SOURCE / rel, RELEASE / rel)
    backups = ROOT / 'backup'
    backups.mkdir(mode=0o700)
    files = {}
    for name in STATIC:
        rel = 'static/'+name
        install(SOURCE / rel, RELEASE / rel)
        for web in WEB:
            target = (web/name).resolve(strict=True)
            if str(target) in files:
                continue
            baseline(rel,target)
            backup = backups / str(len(files))
            shutil.copy2(target,backup)
            files[str(target)] = dict(rel=rel, backup=str(backup), old=digest(target), new=digest(SOURCE/rel))
    MANIFEST.write_text(json.dumps(dict(old=str(old), commit=call('git','-C',SOURCE,'rev-parse','HEAD'),
                                        files=files),indent=2))


@contextmanager
def drain_gateway():
    # Each media segment can need another credential from the gateway. Hold
    # new X Tag claims and let every existing claim finish between HTTP calls.
    directory = DRAIN_DIR
    hold = directory / (TAG_UNIT+'.json')
    directory.mkdir(mode=0o755,parents=True,exist_ok=True)
    marker = directory / ('gateway-switch-%d.tmp' % os.getpid())
    marker.write_text(json.dumps(dict(unit=TAG_UNIT,dependency='x-tag-gateway.service',pid=os.getpid())))
    marker.chmod(0o644)
    try:
        with closing(sqlite3.connect(DISPATCH_DB.as_uri()+'?mode=rw',uri=True)) as db, db:
            db.execute('BEGIN IMMEDIATE')
            os.link(marker,hold)  # An existing maintenance owner keeps its hold.
        while True:
            status = json.loads(call('/usr/bin/python3',DRAIN,'status','--unit='+TAG_UNIT))
            if not hold.exists() or not marker.samefile(hold):
                raise RuntimeError('X Tag admission hold changed')
            if not status['pending'] and not call('ss','-Htn','state','established','( sport = :8898 )'):
                break
            time.sleep(2)
        yield
    finally:
        if hold.exists() and marker.samefile(hold):
            # If both switch and recovery failed, keep dependent jobs queued.
            with urlopen('http://127.0.0.1:8898/healthz',timeout=5) as response:
                if json.load(response).get('ok'):
                    hold.unlink()
        marker.unlink(missing_ok=True)


def switch(rollback, stack):
    manifest = json.loads(MANIFEST.read_text())
    old = Path(manifest['old'])
    before,after = (RELEASE,old) if rollback else (old,RELEASE)
    if LINK.resolve() != before:
        raise RuntimeError('Active X Tag release changed')
    for target,entry in manifest['files'].items():
        if digest(Path(target)) != entry['new' if rollback else 'old']:
            raise RuntimeError('Static baseline changed: '+target)
    stack.enter_context(drain_gateway())
    queue = Path('/mnt/data-disk/x-tag-publisher/submissions/queue.sqlite3')
    if rollback and queue.exists():
        db = stack.enter_context(closing(sqlite3.connect(queue.as_uri()+'?mode=rw',uri=True)))
        db.execute('BEGIN IMMEDIATE')
        if db.execute("SELECT 1 FROM submission WHERE state IN ('queued','processing','retry') LIMIT 1").fetchone():
            raise RuntimeError('Accepted submissions still need the gateway worker')
    temporary = LINK.with_name('.async-'+str(os.getpid()))
    temporary.symlink_to(after)
    os.replace(temporary, LINK)
    try:
        call('systemctl','restart','x-tag-gateway.service')
        for _ in range(60):
            try:
                with urlopen('http://127.0.0.1:8898/healthz', timeout=2) as response:
                    if json.load(response).get('ok'):
                        break
            except OSError:
                pass
            time.sleep(.25)
        else:
            raise RuntimeError('Gateway health check failed')
        for target,entry in manifest['files'].items():
            install(Path(entry['backup']) if rollback else SOURCE/entry['rel'],Path(target))
    except BaseException:
        for target,entry in manifest['files'].items():
            install(SOURCE/entry['rel'] if rollback else Path(entry['backup']),Path(target))
        temporary.symlink_to(before)
        os.replace(temporary, LINK)
        call('systemctl','restart','x-tag-gateway.service')
        raise


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('mode',choices=('stage','activate','rollback'))
    mode = parser.parse_args().mode
    if call('findmnt','-nro','UUID','/mnt/data-disk') != '3e8ac4e8-7770-456d-9e89-2ec5dd405fa8':
        raise RuntimeError('Data disk unavailable')
    if mode=='stage':
        stage()
    else:
        with ExitStack() as stack:
            switch(mode=='rollback',stack)
