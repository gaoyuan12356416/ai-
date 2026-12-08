"""Install the prewarming builder and its FB reader over their exact live baselines."""
import argparse
import json
from pathlib import Path
import shutil
import subprocess
import sys

SOURCE = Path(__file__).resolve().parents[1]
sys.path.insert(0, '/mnt/data-disk/fb-revenue-readiness-20261208/source')
from scripts.deploy_fb_revenue_readiness import restart_current_fb
from scripts.deploy_social_top_percent import HEALTH, atomic, point, run, save, sha

LINKS = {'builder': Path('/opt/fb-planner-catalog/current'), 'owner': Path('/opt/fb-auto-post/current')}
FRESHNESS = 'features/fb_auto_posts/catalog_freshness.py'
FILES = {
    'builder': {'scripts/fb_catalog_refresh.py':'dc9c4a3d352d1ce4e8a6875278848e3f43c00e447a0532094d693e66d37953d6', FRESHNESS:''},
    'owner': {'features/fb_auto_posts/core.py':'602388591808a2df53fab44d65d53ca498d0ad890b09706134406c42ac0e0e7b',
              'features/fb_auto_posts/planning_catalog.py':'dce5d220007983765c913513ec5b271d6e37335f1a43305ec094e5a18c913bdc', FRESHNESS:''},
}
TESTS = {'builder':['test_fb_catalog_prewarm'],
         'owner':['test_fb_planning_catalog','test_fb_manual_plan_history','test_fb_run_summary']}


def prepare(folder):
    assert run('findmnt','-rn','-o','UUID','--mountpoint','/mnt/data-disk')=='3e8ac4e8-7770-456d-9e89-2ec5dd405fa8'
    assert folder.is_relative_to('/mnt/data-disk') and shutil.disk_usage('/mnt/data-disk').free > 3*1024**3
    commit = run('git','-C',SOURCE,'rev-parse','HEAD')
    assert run('git','-C',SOURCE,'branch','-r','--contains',commit)
    assert not run('git','-C',SOURCE,'status','--porcelain','--untracked-files=no')
    folder.mkdir()
    manifest = {'commit':commit, 'targets':{}}
    for target, link in LINKS.items():
        old = link.resolve()
        for name, digest in FILES[target].items():
            assert sha(old/name)==digest, str(old/name)
        candidate = folder/target
        candidate.mkdir()
        run('cp','-a','--reflink=auto',str(old)+'/.',candidate,timeout=180)
        # The builder baseline is a detached worktree. Its Git pointer belongs to the original.
        (candidate/'.git').unlink(missing_ok=True)
        for name in [*FILES[target], *['tests/'+t+'.py' for t in TESTS[target]]]:
            assert (candidate/name).resolve().is_relative_to(candidate)
            atomic(candidate/name, (SOURCE/name).read_bytes())
        subprocess.run([sys.executable,'-B','-m','unittest','-q',*['tests.'+t for t in TESTS[target]]],
                       cwd=candidate,check=True)
        manifest['targets'][target] = {'previous':str(old), 'candidate':str(candidate),
                                       'after':{name:sha(candidate/name) for name in FILES[target]}}
    save(folder/'manifest.json', manifest)


def switch(folder, reverse):
    manifest = json.loads((folder/'manifest.json').read_text())['targets']
    action = 'rollback' if reverse else 'apply'
    for target, link in LINKS.items():
        record = manifest[target]
        old = Path(record['candidate' if reverse else 'previous'])
        new = Path(record['previous' if reverse else 'candidate'])
        assert link.resolve() in (old,new), 'different active release: '+target
        for name, digest in FILES[target].items():
            assert sha(Path(record['previous'])/name)==digest
            assert sha(Path(record['candidate'])/name)==record['after'][name]
        if target=='builder':
            if link.resolve()==old:
                point(link,new)  # The current oneshot keeps its original working directory.
            continue
        before = folder/(action+'-schedulers-before.json')
        if link.resolve()==old:
            run(sys.executable,HEALTH,'snapshot','--lane','fb','--output',before)
            pid = run('systemctl','show','fb-auto-post-service','-p','MainPID','--value')
            point(link,new)
            try:
                restart_current_fb(folder,action)
            except Exception:
                if run('systemctl','show','fb-auto-post-service','-p','MainPID','--value')==pid:
                    point(link,old)
                raise
            finally:
                run(sys.executable,HEALTH,'restore','--baseline',before,'--wait-seconds','25',
                    '--output',folder/(action+'-schedulers-after.json'))
        assert json.loads(run('curl','-fsS','--retry','15','--retry-connrefused','--retry-delay','1',
                              '--max-time','5','http://127.0.0.1:18835/health',timeout=100))['ok']
        pid = run('systemctl','show','fb-auto-post-service','-p','MainPID','--value')
        assert Path('/proc',pid,'cwd').resolve()==new
        assert json.loads((folder/(action+'-schedulers-after.json')).read_text())['ok']
    print(action, {k:str(v.resolve()) for k,v in LINKS.items()})


if __name__=='__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=['prepare','apply','rollback'])
    parser.add_argument('folder',type=Path)
    args=parser.parse_args()
    if args.action=='prepare':
        prepare(args.folder.resolve())
    else:
        switch(args.folder.resolve(), args.action=='rollback')
