"""Install the channel pool from a pinned checkout, preserving current schedules and ledgers."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import urllib.request

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
MAIN = Path('/root/drama_material_service')
WEB = Path('/usr/share/nginx/html')
HEALTH = '/opt/publish-scheduler-health/current/scripts/publish_scheduler_health.py'
API = 'drama-material-api.service'
WORKER = 'youtube-auto-publish-worker.service'
NEW = ['features/youtube_auto_publish/' + name + '.py' for name in ('channel_pool','pool_planner','pool_routes')]
NEW.extend(['static/youtube-channel-pool.js','static/youtube-channel-pool.css'])
LANES = ('x','youtube')


def run(*args):
    return subprocess.check_output(list(map(str,args)),text=True).strip()


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None


def atomic(target, data, reference):
    attrs = reference.stat()
    with tempfile.NamedTemporaryFile(dir=target.parent,delete=False) as f:
        temp = Path(f.name)
        f.write(data)
        f.flush()
        os.fchmod(f.fileno(),attrs.st_mode & 0o777)
        os.fchown(f.fileno(),attrs.st_uid,attrs.st_gid)
        os.fsync(f.fileno())
    try:
        temp.replace(target)
    finally:
        temp.unlink(missing_ok=True)


def verified_entries():
    baseline = json.loads((HERE/'baseline.json').read_text())
    # Install the main entrypoint last, only for releases that change it.
    sources = NEW + sorted(baseline, key=lambda name: name == 'app.py')
    entries = []
    for source in sources:
        after = sha(REPO/source)
        if not after or after != hashlib.sha256(subprocess.check_output(['git','-C',str(REPO),'show','HEAD:'+source])).hexdigest():
            raise RuntimeError('Staged source differs from Git: '+source)
        targets = [MAIN/source]
        if source.startswith('static/'):
            targets.append(WEB/Path(source).name)
        for path in targets:
            if path.is_symlink() or sha(path) != baseline.get(source):
                raise RuntimeError('Live baseline changed, reconcile: '+str(path))
            entries.append(dict(source=source,target=str(path),before=sha(path),after=after))
    return entries


def main(*, restart_worker=True):
    p = argparse.ArgumentParser()
    p.add_argument('action',choices=['check','apply','rollback'])
    args = p.parse_args()
    if run('findmnt','-n','-o','UUID','/mnt/data-disk') != '3e8ac4e8-7770-456d-9e89-2ec5dd405fa8':
        raise RuntimeError('Data disk not available')
    if not REPO.is_relative_to(Path('/mnt/data-disk')) or shutil.disk_usage(REPO).free < 128*1024**2:
        raise RuntimeError('Use the staged data-disk checkout with space for backups')
    folder = REPO.parent/'backup'
    commit = run('git','-C',REPO,'rev-parse','HEAD')
    rollback = args.action == 'rollback'
    manifest = folder/'manifest.json'
    if rollback:
        record = json.loads(manifest.read_text())
        if record['commit'] != commit:
            raise RuntimeError('Use the exact release that was installed')
        entries = record['entries']
        for e in entries:
            if sha(Path(e['target'])) not in (e['after'],e['before']):
                raise RuntimeError('Cannot overwrite later changes: '+e['target'])
            if e['before'] and sha(folder/e['backup']) != e['before']:
                raise RuntimeError('Backup changed: '+e['target'])
    else:
        entries = verified_entries()
        if args.action == 'check':
            print('baseline ok',commit,len(entries))
            return
        folder.mkdir(mode=0o700,exist_ok=False)
        for i,e in enumerate(entries):
            if e['before']:
                e['backup']='before-'+str(i)
                shutil.copy2(e['target'],folder/e['backup'])
                if sha(folder/e['backup']) != e['before']:
                    raise RuntimeError('Backup mismatch')
        record = dict(commit=commit,entries=entries)
    def stage(value):
        record['phase'] = args.action+'_'+value
        (folder/'manifest.tmp').write_text(json.dumps(record,indent=2)+'\n')
        (folder/'manifest.tmp').replace(manifest)
        print(record['phase'],flush=True)

    def pids():
        return {u:run('systemctl','show',u,'-p','MainPID','--value') for u in (API,WORKER)}

    def install(e):
        path=Path(e['target'])
        expected=e['before' if rollback else 'after']
        if sha(path)==expected:
            return
        if sha(path) != e['after' if rollback else 'before']:
            raise RuntimeError('Concurrent edit: '+str(path))
        if not expected:
            path.unlink()
        else:
            source=folder/e['backup'] if rollback else REPO/e['source']
            atomic(path,source.read_bytes(),path if path.exists() else source)
        if sha(path)!=expected:
            raise RuntimeError('Installation mismatch: '+str(path))

    before = args.action+'-before-'
    record[before+'pids']=pids()
    if '0' in record[before+'pids'].values() and not rollback:
        raise RuntimeError('Publishing owner unavailable before activation')
    for lane in LANES:
        run('python3',HEALTH,'snapshot','--lane',lane,'--output',folder/(before+lane+'.json'))
    stage('backed_up')
    if rollback:
        entries=list(reversed(entries))
    for entry in entries:
        if rollback or not entry['source'].startswith('static/'):
            install(entry)
    stage('code_installed')
    try:
        # Normal systemd ExecStop/ExecStartPost perform the in-flight drain.
        run('systemctl','restart',API)
        stage('api_active')
        if restart_worker:
            run('systemctl','restart',WORKER)
            stage('worker_active')
    finally:
        problems=[]
        for lane in LANES:
            after=folder/(args.action+'-after-'+lane+'.json')
            status=subprocess.run(['python3',HEALTH,'restore','--baseline',str(folder/(before+lane+'.json')),
                    '--wait-seconds','25','--output',str(after)],capture_output=True)
            if status.returncode or not json.loads(after.read_text())['ok']:
                problems.append(lane)
        if problems:
            raise RuntimeError('Check scheduling status: '+','.join(problems))
    opener=urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for attempt in range(15):
        try:
            with opener.open('http://127.0.0.1:8787/api/ui/topbar',timeout=5) as res:
                if res.status==200:
                    break
        except OSError:
            pass
        time.sleep(1)
    else:
        raise RuntimeError('API readiness failed')
    if not rollback:
        for e in entries:
            if e['source'].startswith('static/'):
                install(e)
    record[args.action+'-after-pids']=pids()
    if '0' in record[args.action+'-after-pids'].values():
        raise RuntimeError('Service missing')
    for e in entries:
        if sha(Path(e['target'])) != e['before' if rollback else 'after']:
            raise RuntimeError('Source mismatch: '+e['target'])
    stage('verified')


if __name__=='__main__':
    main()
