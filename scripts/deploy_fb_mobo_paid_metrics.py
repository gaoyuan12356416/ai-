"""Scoped GitHub-first deployment of FB Mobo paid-effects selection."""
import argparse
import json
from pathlib import Path
import sys
SOURCE=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(SOURCE))
from scripts import deploy_mobo_social_window as base

base.BASELINE=SOURCE/'ops/fb-mobo-paid-metrics-20261203/baseline.json'
base.CASES['fb'] = [
    'tests.test_fb_mobo_allocation', 'tests.test_fb_mobo_paid_metrics.PaidMetricsTests',
    'tests.test_fb_mobo_launch_window', 'tests.test_fb_mobo_upcoming',
    'tests.test_fb_profile_integration', 'tests.test_fb_hit_profile',
    'scripts.test_moboreels_hit.IdentityTests', 'scripts.test_moboreels_hit.FacebookTests',
]
base.patch_html=lambda raw:raw

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('action',choices=['stage','apply','rollback'])
    p.add_argument('--folder',type=Path,required=True)
    args=p.parse_args();folder=args.folder.resolve()
    assert folder.is_relative_to(Path('/mnt/data-disk'))
    db=Path(base.LANES['fb'][3])
    if args.action=='stage':
        info=base.stage(folder,'fb')
        base.save(folder/'native-before.json',base.prior.native_state('fb',db))
    else:
        info=base.apply(folder,'fb',args.action=='rollback')
        after=base.prior.native_state('fb',db)
        before=json.loads((folder/'native-before.json').read_text())
        info['template_flags_unchanged']=after['templates']==before['templates']
        base.save(folder/('native-'+args.action+'-after.json'),after)
        base.save(folder/'manifest.json',info)
    print(json.dumps({k:info.get(k) for k in ('platform','commit','status','config_unchanged','template_flags_unchanged','verified_at')}),flush=True)
