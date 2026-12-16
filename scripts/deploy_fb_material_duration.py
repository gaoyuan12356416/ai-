"""Deploy Facebook material duration fallback. Roll back code, never the ledger."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

import deploy_fb_candidate_queue as deploy

deploy.BASE = '008d4b89a59be724c8e24f26ae822084e0ea41b0'
deploy.FILES = ['features/material_duration.py','features/fb_auto_posts/moboreels.py',
                'features/fb_auto_posts/repositories.py']
deploy.ASSETS = ()


def stage(folder):
    deploy.prepare(folder)
    candidate = folder / 'candidate'
    for name in deploy.FILES:
        compile((candidate / name).read_bytes(), name, 'exec')
    suites = ('test_fb_material_duration_store','test_fb_pool_balance', 'test_fb_mobo_allocation', 'test_fb_mobo_upcoming',
              'test_fb_social_mobo', 'test_fb_mobo_paid_metrics', 'test_fb_profile_integration',
              'test_fb_profile_selection', 'test_fb_drama_limit', 'test_dw_fb_coverage',
              'test_fb_catalog_plan', 'test_fb_hit_material_batch', 'test_fb_hit_profile',
              'test_fb_hit_receipt', 'test_fb_mobo_launch_window', 'test_fb_planning_catalog')
    for filename in suites:
        name = 'tests/' + filename + '.py'
        deploy.atomic(candidate/name,(deploy.SOURCE/name).read_bytes())
    log = folder / 'balance-tests.log'
    with log.open('w') as out:
        subprocess.run([sys.executable,'-B','-m','unittest','-q',*['tests.'+s for s in suites],
                        'scripts.test_fb_auto_validation'],
                       env=dict(os.environ, PYTHONPATH=str(candidate/'tests')),
                       cwd=candidate,stdout=out,stderr=subprocess.STDOUT,check=True,timeout=180)
    (folder/'balance-tests.ok').touch()
    print(log.read_text()[-180:])


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=('stage','apply','rollback'))
    parser.add_argument('folder',type=Path)
    args = parser.parse_args()
    folder = args.folder.resolve()
    assert folder.is_relative_to('/mnt/data-disk') and deploy.run(
        'findmnt','-rn','-o','UUID','--mountpoint','/mnt/data-disk')=='3e8ac4e8-7770-456d-9e89-2ec5dd405fa8'
    if args.action == 'stage':
        stage(folder)
    else:
        assert (folder/'balance-tests.ok').exists()
        info = json.loads((folder/'manifest.json').read_text())
        assert deploy.run('git','-C',deploy.SOURCE,'rev-parse','HEAD') == info['commit']
        deploy.switch(folder,args.action=='rollback')
