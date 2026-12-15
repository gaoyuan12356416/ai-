"""Reuse the deployed FB owner's checked backup, drain and scheduler restoration."""
import argparse
from pathlib import Path
import subprocess
import sys
import deploy_fb_candidate_queue as deploy

deploy.BASE = '5a8fe27c80d485d986f681d2b64b51d9151dc9c5'
deploy.FILES = ['features/material_products.py', 'features/moboreels_hit.py'] + [
    'features/fb_auto_posts/' + name + '.py'
    for name in ('mobo_paid_metrics', 'moboreels', 'upcoming', 'validation')]
deploy.ASSETS = ('fb-auto-publish-template.html', 'fb-auto-publish-templates.html', 'fb-auto-publish-templates.js')


def execute(action, folder):
    if not folder.is_relative_to('/mnt/data-disk') or not Path('/mnt/data-disk').is_mount():
        raise ValueError('data disk not mounted')
    if action == 'prepare':
        for root in deploy.ROOTS:
            assert deploy.sha(root / 'material-product-picker.js') == deploy.digest(deploy.BASE, 'static/material-product-picker.js')
        deploy.prepare(folder)
        test = 'tests/test_fb_social_mobo.py'
        deploy.atomic(folder/'candidate'/test, (deploy.SOURCE/test).read_bytes())
        subprocess.run([sys.executable,'-B','-m','unittest','-q','tests.test_fb_social_mobo',
                        'tests.test_fb_mobo_paid_metrics','tests.test_fb_mobo_upcoming',
                        'tests.test_fb_mobo_allocation'], cwd=folder/'candidate',check=True,timeout=140)
        (folder/'social-tests.ok').touch()
    else:
        assert (folder/'social-tests.ok').exists()
        deploy.switch(folder, action=='rollback')


if __name__=='__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=['prepare','apply','rollback'])
    parser.add_argument('folder', type=Path)
    args = parser.parse_args()
    execute(args.action,args.folder.resolve())
