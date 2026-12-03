"""Deploy only the X Tag Mobo paid-effects adapter from a pushed GitHub commit."""
import argparse
import json
from pathlib import Path
import sys

SOURCE=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(SOURCE))
from scripts import deploy_mobo_social_window as base

base.BASELINE=SOURCE/'ops/mobo-paid-metrics-20261203/baseline.json'
base.CASES['x']=[
    'tests.test_x_mobo_paid_metrics','scripts.test_x_auto_post_selector',
    'scripts.test_tag_mobo_catalog','tests.test_moboreels_launch_time.TagPastWindowTests',
    'tests.test_x_mobo_upcoming',
]
# There is no static/UI change in this release.
base.patch_html=lambda raw:raw

if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=['stage','apply','rollback'])
    parser.add_argument('--folder',type=Path,required=True)
    args=parser.parse_args();folder=args.folder.resolve()
    assert folder.is_relative_to(Path('/mnt/data-disk'))
    db=Path(base.LANES['x'][3])
    if args.action=='stage':
        info=base.stage(folder,'x')
        base.save(folder/'native-before.json',base.prior.native_state('x',db))
    else:
        info=base.apply(folder,'x',args.action=='rollback')
        after=base.prior.native_state('x',db)
        before=json.loads((folder/'native-before.json').read_text())
        info['template_flags_unchanged']=after['templates']==before['templates']
        base.save(folder/('native-'+args.action+'-after.json'),after)
        base.save(folder/'manifest.json',info)
    print(json.dumps({k:info.get(k) for k in ('platform','commit','status','config_unchanged','template_flags_unchanged','verified_at')}),flush=True)
