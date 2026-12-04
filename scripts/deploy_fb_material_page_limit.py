"""Install or roll back the FB template editor and its matching allocator together."""
import argparse
import hashlib
import json
from pathlib import Path
import sys

SOURCE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SOURCE))
from scripts import deploy_mobo_social_window as deploy

HTML = 'fb-auto-publish-template.html'
JS = 'fb-auto-publish-template.js'
STATIC_BEFORE = {HTML: 'c89174c0b8d13bffe7106e421e2a3fe8d3f30e0787f72b281807932eb30ebd69',
                 JS: '6e6e0b08a5f0af6f596212068b05ed22ddeeb9c20d2576d26049c8a645773eae'}
deploy.BASELINE = SOURCE / 'ops/fb-material-page-limit-20261204/baseline.json'
deploy.CASES['fb'] = [
    'scripts.test_fb_auto_validation', 'tests.test_fb_profile_integration', 'tests.test_fb_mobo_allocation',
    'tests.test_fb_mobo_upcoming', 'tests.test_fb_skipped_recovery', 'tests.test_fb_original_template',
    'tests.test_fb_page_task_isolation.PageIsolationTest.test_future_pool_extension_can_select_other_material_after_unknown',
]


def editor(name, before):
    if hashlib.sha256(before).hexdigest() != STATIC_BEFORE[name]:
        raise RuntimeError('editor_changed:' + name)
    return (SOURCE / 'static' / name).read_bytes()


def stage(folder):
    deploy.patch_html = lambda raw: editor(HTML, raw)
    original_tests = deploy.tests

    def test_candidate(candidate, output, lane):
        # This operator CLI supplies the checkpoint fixture and is absent from
        # the production sidecar. Only the test subprocess needs to import it.
        name = 'scripts/recover_fb_skipped_runs.py'
        fixture = deploy.private_path(candidate, name)
        if fixture.exists():
            return original_tests(candidate, output, lane)
        deploy.atomic(fixture, (SOURCE/name).read_bytes())
        try:
            return original_tests(candidate, output, lane)
        finally:
            fixture.unlink()

    deploy.tests = test_candidate
    info = deploy.stage(folder, 'fb')
    candidate = Path(info['candidate'])
    relative = 'static/' + JS
    js = deploy.private_path(candidate, relative)
    deploy.atomic(js, editor(JS, js.read_bytes()))
    info['files'][relative] = {'before':STATIC_BEFORE[JS], 'after':deploy.release.sha(js)}
    for root in (Path('/usr/share/nginx/html'), Path('/root/drama_material_service/static')):
        path = (root / JS).resolve()
        if str(path) in info['static']:
            continue
        idx = len(info['static'])
        backup, next_file = folder / f'static-{idx}.before', folder / f'static-{idx}.after'
        backup.write_bytes(path.read_bytes())
        next_file.write_bytes(editor(JS, backup.read_bytes()))
        info['static'][str(path)] = dict(before=STATIC_BEFORE[JS], after=deploy.release.sha(next_file),
                                         backup=str(backup), next=str(next_file))
    info['candidate_image'] = deploy.prior.runtime_image(candidate)
    deploy.prior.verify_images(info)
    deploy.save(folder/'manifest.json', info)
    return info


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['stage','apply','rollback'])
    parser.add_argument('--folder', type=Path, required=True)
    args = parser.parse_args()
    folder = args.folder.resolve()
    if not folder.is_relative_to(deploy.DATA):
        parser.error('expected a deployment folder on the data disk')
    info = stage(folder) if args.action == 'stage' else deploy.apply(folder,'fb',args.action=='rollback')
    print(json.dumps({k:info.get(k) for k in ('status','commit','platform','config_unchanged','verified_at')}))
