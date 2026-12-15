"""Stage and activate only the FB template planner, retaining the live ledger."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

import deploy_fb_candidate_queue as deploy

deploy.BASE = '16d5362d24523294570977a90e6a93ec6d674198'
deploy.FILES = ['features/fb_auto_posts/' + name + '.py' for name in
                ('core','drama_limit','catalog_plan','repositories','release_coverage',
                 'mobo_allocation','moboreels','pool_extension','skipped_recovery')]
deploy.ASSETS = ()


def stage(folder):
    deploy.prepare(folder)
    candidate = folder / 'candidate'
    for name in deploy.FILES:
        compile((candidate / name).read_bytes(), name, 'exec')
    suites = ('test_fb_drama_limit','test_fb_mobo_allocation','test_fb_profile_integration',
              'test_fb_catalog_plan','test_dw_fb_coverage','test_fb_mobo_upcoming')
    for filename in [*suites,'test_social_top_percent']:
        name = 'tests/' + filename + '.py'
        deploy.atomic(candidate/name,(deploy.SOURCE/name).read_bytes())
    log = folder / 'limits-tests.log'
    with log.open('w') as out:
        subprocess.run([sys.executable,'-B','-m','unittest','-q',*['tests.'+s for s in suites]],
                       env=dict(os.environ, PYTHONPATH=str(candidate/'tests')),
                       cwd=candidate,stdout=out,stderr=subprocess.STDOUT,check=True,timeout=180)
    (folder/'limits-tests.ok').touch()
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
        assert (folder/'limits-tests.ok').exists()
        info = json.loads((folder/'manifest.json').read_text())
        assert deploy.run('git','-C',deploy.SOURCE,'rev-parse','HEAD') == info['commit']
        deploy.switch(folder,args.action=='rollback')
