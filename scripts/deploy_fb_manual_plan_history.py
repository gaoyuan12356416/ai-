"""Roll out the manual-plan history projection and its two published assets."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys

SRC = Path(__file__).resolve().parents[1]
PRIOR_TOOLS = Path('/mnt/data-disk/fb-revenue-readiness-20261208/source')
sys.path.insert(0, str(PRIOR_TOOLS))
from scripts.deploy_fb_revenue_readiness import restart_current_fb
from scripts.deploy_social_top_percent import HEALTH, atomic, point, run, save, sha

LINK = Path('/opt/fb-auto-post/current')
ROOTS = (Path('/usr/share/nginx/html'), Path('/root/drama_material_service/static'))
ASSETS = ('fb-auto-publish-runs.js', 'fb-auto-publish-runs.html')
CORE = 'features/fb_auto_posts/core.py'


def expected(commit, filename):
    content = subprocess.check_output(['git','-C',str(SRC),'show',commit+':'+filename])
    return hashlib.sha256(content).hexdigest()


def prepare(folder):
    assert run('findmnt','-rn','-o','UUID','--mountpoint','/mnt/data-disk')=='3e8ac4e8-7770-456d-9e89-2ec5dd405fa8'
    assert folder.is_relative_to('/mnt/data-disk') and shutil.disk_usage(folder.parent).free>2*1024**3
    old = LINK.resolve()
    assert sha(old/CORE)==expected('05248f26',CORE)
    assert not run('git','-C',SRC,'status','--porcelain','--untracked-files=no')
    commit = run('git','-C',SRC,'rev-parse','HEAD')
    assert run('git','-C',SRC,'branch','-r','--contains',commit)
    folder.mkdir()
    candidate = folder/'candidate'
    candidate.mkdir()
    run('cp','-a','--reflink=auto',str(old)+'/.',candidate,timeout=180)
    for name in [CORE, *['static/'+a for a in ASSETS], 'tests/test_fb_manual_plan_history.py',
                 'tests/test_fb_run_summary.py']:
        assert (candidate/name).resolve().is_relative_to(candidate)
        atomic(candidate/name,(SRC/name).read_bytes())
    subprocess.run([sys.executable,'-B','-m','unittest','tests.test_fb_manual_plan_history',
                    'tests.test_fb_run_summary','-q'],cwd=candidate,check=True)
    assets = []
    for root in ROOTS:
        for name in ASSETS:
            target = root/name
            assert sha(target)==expected('db1bdcd4','static/'+name),str(target)
            backup = folder/('before-'+str(len(assets)))
            shutil.copy2(target,backup)
            assets.append(dict(path=str(target),before=sha(backup),backup=str(backup),
                               after=sha(candidate/'static'/name)))
    save(folder/'manifest.json',dict(previous=str(old),candidate=str(candidate),commit=commit,
         before=sha(old/CORE),after=sha(candidate/CORE),assets=assets))


def switch(folder,reverse):
    manifest = json.loads((folder/'manifest.json').read_text())
    old = Path(manifest['candidate' if reverse else 'previous'])
    new = Path(manifest['previous' if reverse else 'candidate'])
    assert LINK.resolve() in (old,new) and sha(old/CORE)==manifest['after' if reverse else 'before']
    assert sha(new/CORE)==manifest['before' if reverse else 'after']
    action = 'rollback' if reverse else 'apply'
    before = folder/(action+'-schedulers-before.json')
    if LINK.resolve()==old:
        for asset in manifest['assets']:
            assert sha(asset['path'])==asset['after' if reverse else 'before']
        run(sys.executable,HEALTH,'snapshot','--lane','fb','--output',before)
        pid = run('systemctl','show','fb-auto-post-service','-p','MainPID','--value')
        point(LINK,new)
        try:
            restart_current_fb(folder,action)
        except Exception:
            if run('systemctl','show','fb-auto-post-service','-p','MainPID','--value')==pid:
                point(LINK,old)
            raise
        finally:
            run(sys.executable,HEALTH,'restore','--baseline',before,'--wait-seconds','25',
                '--output',folder/(action+'-schedulers-after.json'))
    else:
        # Resume a completed service switch without interrupting it a second time.
        pid = run('systemctl','show','fb-auto-post-service','-p','MainPID','--value')
        assert Path('/proc',pid,'cwd').resolve()==new and before.is_file()
        run(sys.executable,HEALTH,'restore','--baseline',before,'--wait-seconds','25',
            '--output',folder/(action+'-schedulers-after.json'))
    assert json.loads(run('curl','-fsS','--retry','12','--retry-connrefused','--retry-delay','1',
                          '--max-time','6','http://127.0.0.1:18835/health',timeout=95))['ok']
    for asset in manifest['assets']:
        target = Path(asset['path'])
        assert sha(target) in (asset['before'],asset['after'])
        source = Path(asset['backup']) if reverse else new/'static'/target.name
        assert sha(source)==asset['before' if reverse else 'after']
        atomic(target,source.read_bytes())
    print(action,manifest['commit'],LINK.resolve(),flush=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('action',choices=['prepare','apply','rollback'])
    parser.add_argument('folder',type=Path)
    args=parser.parse_args()
    folder=args.folder.resolve()
    if args.action=='prepare': prepare(folder)
    else: switch(folder,args.action=='rollback')
