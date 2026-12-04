"""Scoped FB configuration edit deployment; preserve live overlays and all ledgers."""
import argparse
from contextlib import closing
import difflib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys

SOURCE = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(SOURCE))
from scripts import deploy_mobo_social_window as deploy

BASE = '58f6cafb584fb6384684bc97e277bb59653e2c84'
FILES = ('features/fb_auto_posts/core.py','features/fb_auto_posts/upcoming.py',
         'static/fb-auto-publish-template.html','static/fb-auto-publish-template.js')
CASES = ['tests.test_fb_template_save_independent','tests.test_fb_template_edit_performance',
         'scripts.test_fb_target_midnight','tests.test_fb_mobo_upcoming','tests.test_fb_original_template']
CASES += ['tests.test_fb_page_task_isolation.PageIsolationTest.'+name for name in (
    'test_unknown_manual_only_blocks_same_pair',
    'test_same_material_unknown_cannot_execute_even_from_another_batch',
    'test_cross_family_unknown_is_material_scoped_and_live_write_is_serial',
    'test_concurrent_claims_still_allow_only_one_page_write',
    'test_original_attempt_can_save_late_acceptance_without_touching_new_writer',
    'test_auto_expired_workers_settle_without_replaying_or_releasing_live_work',
    'test_exact_known_id_unknown_can_only_be_claimed_for_readback')]


def patch_bytes(raw, name):
    baseline = subprocess.check_output(['git','-C',str(SOURCE),'show',BASE+':'+name]).decode()
    desired = (SOURCE/name).read_text()
    current = raw.decode()
    matcher = difflib.SequenceMatcher(a=baseline.splitlines(True),b=desired.splitlines(True),autojunk=False)
    for group in matcher.get_grouped_opcodes(2):
        before = ''.join(matcher.a[group[0][1]:group[-1][2]])
        after = ''.join(matcher.b[group[0][3]:group[-1][4]])
        if not before or current.count(before)!=1:
            raise RuntimeError('patch_context_changed:'+name)
        current=current.replace(before,after,1)
    if name.endswith('.py'): compile(current,name,'exec')
    return current.encode()


def stage(folder):
    assert deploy.release.run('findmnt','-rn','-o','UUID','--mountpoint',deploy.DATA)=='3e8ac4e8-7770-456d-9e89-2ec5dd405fa8'
    assert shutil.disk_usage(deploy.DATA).free>2*1024**3
    commit=deploy.verify_source(SOURCE,'HEAD')
    link,unit,port,db,_=deploy.LANES['fb']
    previous=Path(link).resolve(strict=True)
    assert Path('/proc',deploy.fb.show(unit,'MainPID'),'cwd').resolve()==previous
    folder.mkdir(parents=True,exist_ok=False)
    folder.chmod(0o755)
    candidate=folder/'candidate'
    candidate.mkdir()
    deploy.release.run('cp','-a','--reflink=auto',str(previous)+'/.',candidate,timeout=180)
    info=dict(platform='fb',commit=commit,source=str(SOURCE),previous=str(previous),candidate=str(candidate),
              previous_image=deploy.prior.runtime_image(previous),files={},static={},status='prepared',
              config_before=deploy.config_digest(db,'fb'),
              main_api_pid=deploy.fb.show('drama-material-api.service','MainPID'))
    for name in FILES:
        path=deploy.private_path(candidate,name)
        raw=(previous/name).read_bytes()
        backup=folder/'code-before'/name
        backup.parent.mkdir(parents=True,exist_ok=True)
        backup.write_bytes(raw)
        deploy.atomic(path,patch_bytes(raw,name))
        info['files'][name]=dict(before=deploy.release.sha(backup),after=deploy.release.sha(path))
        if not name.startswith('static/'): continue
        for root in (Path('/usr/share/nginx/html'),Path('/root/drama_material_service/static')):
            dest=(root/Path(name).name).resolve()
            if str(dest) in info['static']:continue
            index=len(info['static'])
            old,new=folder/f'static-{index}.before',folder/f'static-{index}.after'
            old.write_bytes(dest.read_bytes())
            new.write_bytes(patch_bytes(old.read_bytes(),name))
            info['static'][str(dest)]=dict(before=deploy.release.sha(old),after=deploy.release.sha(new),backup=str(old),next=str(new))
    deploy.CASES['fb']=CASES
    isolated={
        'STORY_COPY_ROOT':str(folder/'test-story'),
        'FB_AUTO_POST_SHORT_LINK_ROOT':str(folder/'test-links'),
        'FB_AUTO_PROFILE_ROOT':str(folder/'test-profile'),
    }
    previous_env={key:os.environ.get(key) for key in isolated}
    try:
        os.environ.update(isolated)
        deploy.tests(candidate,folder,'fb')
    finally:
        for key,value in previous_env.items():
            if value is None:os.environ.pop(key,None)
            else:os.environ[key]=value
    with closing(sqlite3.connect(Path(db).as_uri()+'?mode=ro',uri=True,timeout=10)) as src:
        src.execute('BEGIN')
        src.execute('SELECT rootpage FROM sqlite_master LIMIT 1').fetchone()
        target=folder/'ledger-before.sqlite3'
        target.touch(mode=0o600)
        with closing(sqlite3.connect(target)) as dst:
            src.backup(dst,pages=512,sleep=.05)
            assert dst.execute('PRAGMA quick_check').fetchone()[0]=='ok'
        src.rollback()
    info['candidate_image']=deploy.prior.runtime_image(candidate)
    deploy.prior.verify_images(info)
    deploy.save(folder/'manifest.json',info)
    return info


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('action',choices=['stage','apply','rollback'])
    p.add_argument('--folder',type=Path,required=True)
    args=p.parse_args()
    folder=args.folder.resolve()
    assert folder.is_relative_to(deploy.DATA)
    if args.action=='stage':info=stage(folder)
    else:
        info=deploy.apply(folder,'fb',args.action=='rollback')
        assert deploy.fb.show('drama-material-api.service','MainPID')==info['main_api_pid'],'main_api_changed'
    print(json.dumps({k:info.get(k) for k in ('status','commit','config_unchanged','verified_at')}),flush=True)
