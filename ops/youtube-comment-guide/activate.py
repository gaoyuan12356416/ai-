"""Use the existing API/worker drain and scheduler checks with the pinned guide file list."""
import importlib.util
import json
from pathlib import Path
import subprocess
import sys

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
BASE = '507b508769f20d9d5849644743f5344f944a9bc7'
CANON = Path('/mnt/data-disk/pipeline-dispatch/youtube-publish-recovery-10f82f4fa075')
BRIDGE = 'features/pipeline_dispatch/youtube_native.py'
spec = importlib.util.spec_from_file_location('deploy_pool', REPO/'ops/youtube-channel-pool-20261214/deploy.py')
deploy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(deploy)
run, sha = deploy.run, deploy.sha
unit = 'pipeline-youtube-canonical.service'


def entries():
    paths = run('git','-C',REPO,'diff','--name-only',BASE,'HEAD','--','app.py','static',
                'features/youtube_auto_publish','features/drama_synthesis/core.py').splitlines()
    paths.sort(key=lambda name:(not name.endswith('production.py'),name=='app.py',name.endswith('.html')))
    files=[]
    for name in paths:
        src=REPO/name
        blob=run('git','-C',REPO,'rev-parse','HEAD:'+name)
        if run('git','hash-object',src)!=blob:
            raise RuntimeError('Staging drift: '+name)
        targets=[deploy.MAIN/name]
        if name.startswith('static/'):
            targets.append(deploy.WEB/src.name)
        for target in targets:
            before=None if name.endswith('/production.py') else run('git','-C',REPO,'rev-parse',BASE+':'+name)
            if target.is_symlink() or (run('git','hash-object',target) if target.exists() else None)!=before:
                raise RuntimeError('Live baseline changed: '+str(target))
            files.append(dict(source=name,target=str(target),before=sha(target),after=sha(src)))
    return files


def canonical(rollback):
    folder=REPO.parent/'canonical-backup'
    folder.mkdir(exist_ok=True)
    live=CANON/BRIDGE
    old=run('git','-C',REPO,'rev-parse',BASE+':'+BRIDGE)
    new=run('git','-C',REPO,'rev-parse','HEAD:'+BRIDGE)
    before,after=(new,old) if rollback else (old,new)
    if run('git','hash-object',live)!=before:
        raise RuntimeError('Canonical bridge drift')
    source=folder/'before.py' if rollback else REPO/BRIDGE
    if run('git','hash-object',source)!=after:
        raise RuntimeError('Invalid bridge candidate')
    if not rollback:
        (folder/'before.py').write_bytes(live.read_bytes())
    phase='rollback' if rollback else 'apply'
    snapshot=folder/(phase+'-before.json')
    run('python3',deploy.HEALTH,'snapshot','--lane','youtube','--output',snapshot)
    deploy.atomic(live,source.read_bytes(),live)
    try:
        run('systemctl','restart',unit)
        run('systemctl','is-active',unit)
    finally:
        result=folder/(phase+'-after.json')
        run('python3',deploy.HEALTH,'restore','--baseline',snapshot,'--wait-seconds','25','--output',result)
        assert json.loads(result.read_text())['ok']
    assert run('git','hash-object',live)==after
    print(phase,unit,run('systemctl','show',unit,'-p','MainPID','--value'))


if __name__=='__main__':
    if sys.argv[1] in ('canonical','undo-canonical'):
        canonical(sys.argv[1]=='undo-canonical')
    else:
        deploy.verified_entries=entries
        deploy.main()
