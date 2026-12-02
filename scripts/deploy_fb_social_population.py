"""Deploy only the FB population reader; preserve native workers and all ledgers."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile

SOURCE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SOURCE))
NAME = 'features/fb_auto_posts/social_population.py'
ROOT = Path('/opt/fb-auto-post/current')
UNIT = 'fb-auto-post-service.service'
BEFORE = 'f65beb523f992efc2dcb4f16d206163a7b804320097dad6efa0c1f201f4c279b'
HEALTH = '/opt/publish-scheduler-health/current/scripts/publish_scheduler_health.py'
DB = Path('/mnt/data-disk/fb-auto-post-publisher/fb-auto-post.sqlite3')


def run(*args):
    return subprocess.check_output(list(map(str,args)),text=True,timeout=60).strip()


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def save(path, value):
    path.write_text(json.dumps(value,ensure_ascii=False,indent=2)+'\n')


def config_hash():
    conn = sqlite3.connect(DB.as_uri()+'?mode=ro',uri=True)
    try:
        rows = conn.execute('SELECT template_id,version,config_json FROM fb_auto_template_version ORDER BY 1,2').fetchall()
        return hashlib.sha256(json.dumps(rows,ensure_ascii=False).encode()).hexdigest()
    finally:
        conn.close()


def atomic(path, content):
    old = path.stat()
    with tempfile.NamedTemporaryFile(dir=path.parent,delete=False) as stream:
        stream.write(content)
        temp = Path(stream.name)
    temp.chmod(old.st_mode & 0o7777)
    os.chown(temp,old.st_uid,old.st_gid)
    temp.replace(path)


def stage(folder):
    assert run('findmnt','-rn','-o','UUID','--mountpoint','/mnt/data-disk') == '3e8ac4e8-7770-456d-9e89-2ec5dd405fa8'
    assert shutil.disk_usage('/mnt/data-disk').free > 1024**3
    assert not run('git','-C',SOURCE,'status','--porcelain','--untracked-files=no')
    commit = run('git','-C',SOURCE,'rev-parse','HEAD')
    assert run('git','-C',SOURCE,'branch','-r','--contains',commit), 'pushed_commit_required'
    target = (ROOT/NAME).resolve()
    assert sha(target) == BEFORE, 'preserve_live_changes'
    content = (SOURCE/NAME).read_bytes()
    compile(content,NAME,'exec')
    folder.mkdir(parents=True,exist_ok=False)
    folder.chmod(0o700)
    shutil.copy2(target,folder/'population.before.py')
    (folder/'population.after.py').write_bytes(content)
    info = dict(commit=commit,target=str(target),runtime=str(ROOT.resolve()),
        before=BEFORE,after=sha(folder/'population.after.py'),config_before=config_hash(),status='staged')
    save(folder/'manifest.json',info)
    print(json.dumps(info),flush=True)


def switch(folder, rollback=False):
    from scripts.deploy_hit_drama_launch_window import restart_fb
    info = json.loads((folder/'manifest.json').read_text())
    assert str(ROOT.resolve()) == info['runtime'], 'preserve_newer_release'
    target = Path(info['target'])
    expected, selected = ('after','before') if rollback else ('before','after')
    assert sha(target) == info[expected], 'preserve_later_edits'
    content = (folder/('population.'+selected+'.py')).read_bytes()
    assert hashlib.sha256(content).hexdigest() == info[selected]
    action = 'rollback' if rollback else 'apply'
    baseline = folder/(action+'-schedulers-before.json')
    run(sys.executable,HEALTH,'snapshot','--lane','fb','--output',baseline)
    info.update(action=action,old_pid=run('systemctl','show',UNIT,'-p','MainPID','--value'),
        native_pid=run('systemctl','show','pipeline-cos-native-fb.service','-p','MainPID','--value'),
        status='switching')
    save(folder/'manifest.json',info)
    atomic(target,content)
    try:
        restart_fb(folder,action)
    except Exception:
        if run('systemctl','show',UNIT,'-p','MainPID','--value') == info['old_pid']:
            atomic(target,(folder/('population.'+expected+'.py')).read_bytes())
            info['status'] = 'unchanged_after_drain_failure'
            save(folder/'manifest.json',info)
        raise
    finally:
        run(sys.executable,HEALTH,'restore','--baseline',baseline,'--wait-seconds','25',
            '--output',folder/(action+'-schedulers-after.json'))
    verify(folder)


def verify(folder):
    info = json.loads((folder/'manifest.json').read_text())
    action = info['action']
    expected = 'before' if action=='rollback' else 'after'
    assert str(ROOT.resolve()) == info['runtime']
    assert sha(info['target']) == info[expected]
    assert run('systemctl','is-active',UNIT) == 'active'
    assert run('systemctl','show',UNIT,'-p','MainPID','--value') != info['old_pid']
    run('curl','--max-time','8','-fsS','http://127.0.0.1:18835/health')
    run(sys.executable,HEALTH,'restore','--baseline',folder/(action+'-schedulers-before.json'),
        '--wait-seconds','25','--output',folder/(action+'-schedulers-after.json'))
    info.update(status='rolled_back' if action=='rollback' else 'active',
        config_unchanged=config_hash()==info['config_before'],
        native_pid_unchanged=run('systemctl','show','pipeline-cos-native-fb.service','-p','MainPID','--value')==info['native_pid'])
    save(folder/'manifest.json',info)
    print(json.dumps(info),flush=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=['stage','apply','rollback','verify'])
    parser.add_argument('folder',type=Path)
    args=parser.parse_args()
    folder=args.folder.resolve()
    assert folder.is_relative_to('/mnt/data-disk')
    if args.action=='stage': stage(folder)
    elif args.action=='verify': verify(folder)
    else: switch(folder,args.action=='rollback')
