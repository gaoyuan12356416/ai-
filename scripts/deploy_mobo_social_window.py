"""Overlay the committed social launch clock on the three existing selectors."""
import argparse
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import time

SOURCE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SOURCE))
from scripts import deploy_mobo_upcoming as prior
from scripts import deploy_hit_drama as release
from scripts import deploy_fb_skipped_recheck as fb
from scripts.deploy_fb_profile_priority import owner_active
from scripts.deploy_pipeline_runtime import verify_source

DATA = Path('/mnt/data-disk')
BASELINE = SOURCE / 'ops/mobo-social-window-20261203/baseline.json'
LANES = {
    'fb': ('/opt/fb-auto-post/current','fb-auto-post-service.service',18835,
           '/mnt/data-disk/fb-auto-post-publisher/fb-auto-post.sqlite3','fb-auto-publish-template.html'),
    'x': ('/opt/x-tag-publisher/current','x-tag-auto.service',18843,
          '/mnt/data-disk/x-tag-publisher/auto/x-auto-post.sqlite3','x-tag-auto-publish-template.html'),
    'legacy_x': ('/opt/x-post-automation/current','x-auto-post-service.service',18833,
                 '/mnt/data-disk/x-auto-post-publisher/x-auto-post.sqlite3','x-auto-publish-template.html'),
}
CASES = {
    'fb': ['tests.test_moboreels_launch_time.ClockTests','tests.test_moboreels_upcoming',
           'tests.test_fb_mobo_launch_window','tests.test_fb_mobo_upcoming'],
    'x': ['tests.test_moboreels_launch_time.ClockTests','tests.test_moboreels_launch_time.TagPastWindowTests',
          'tests.test_moboreels_upcoming','tests.test_x_mobo_upcoming','scripts.test_tag_mobo_catalog'],
    'legacy_x': ['tests.test_moboreels_launch_time.ClockTests','tests.test_moboreels_launch_time.LegacyPastWindowTests'],
}


def save(path, value):
    Path(path).write_text(json.dumps(value,ensure_ascii=False,indent=2)+'\n')


def atomic(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True,exist_ok=True)
    meta = path.stat() if path.exists() else None
    temp = path.with_name(path.name + '.mobo-next')
    temp.write_bytes(data)
    temp.chmod(meta.st_mode & 0o7777 if meta else 0o644)
    if meta:
        os.chown(temp,meta.st_uid,meta.st_gid)
    temp.replace(path)


def private_path(root, relative):
    """Detach only overlaid symlinks; the live tree must never be edited by staging."""
    path = root
    for part in Path(relative).parts:
        path = path / part
        if path.is_symlink():
            origin = path.resolve()
            path.unlink()
            if origin.is_dir():
                shutil.copytree(origin,path,symlinks=True)
            else:
                shutil.copy2(origin,path)
    assert path.resolve().is_relative_to(root.resolve()), 'overlay_escaped_candidate'
    return path


def patch_html(raw):
    text=raw.decode('utf-8')
    note='<div class="helper" data-mobo-launch-clock="social">MoboReels 按社媒剧库上架时间（北京时间）筛选。</div>'
    if note in text:
        return raw
    text,n=re.subn(r'(<input id="(?:launchDays|dramaLaunchWindowDays)"[^>]*>)',
                   lambda m:m[0]+'\n                    '+note,text)
    assert n==1, 'launch_input_anchor_changed'
    return text.encode('utf-8')


def config_digest(db,lane):
    with closing(sqlite3.connect(Path(db).as_uri()+'?mode=ro',uri=True,timeout=10)) as conn:
        conn.execute('PRAGMA query_only=ON')
        table='fb_auto_template_version' if lane=='fb' else 'x_auto_template_version'
        rows=conn.execute('SELECT template_id,version,config_json FROM '+table+' ORDER BY 1,2').fetchall()
    return hashlib.sha256(json.dumps(rows,ensure_ascii=False).encode()).hexdigest()


def tests(candidate,folder,lane):
    # Copy fixture dependencies to the actual composite runtime, without changing it.
    pending={'.'.join(case.split('.')[:2]).replace('.','/')+'.py' for case in CASES[lane]}
    done=set()
    while pending:
        name=pending.pop()
        if name in done:continue
        done.add(name)
        src=SOURCE/name
        pending.update(prior.test_dependencies(src)-done)
        atomic(private_path(candidate,name),src.read_bytes())
    for package in ('tests','scripts'):
        if not (candidate/package/'__init__.py').exists():
            atomic(private_path(candidate,package+'/__init__.py'),b'')
    result=subprocess.run([sys.executable,'-B','-m','unittest','-v',*CASES[lane]],cwd=candidate,
                          capture_output=True,text=True,timeout=180)
    (folder/'tests.txt').write_text(result.stdout+result.stderr)
    if result.returncode or 'Ran 0 tests' in result.stderr:
        raise RuntimeError('candidate_tests_failed:'+lane+':'+result.stderr[-4500:])


def stage(folder,lane):
    assert release.run('findmnt','-rn','-o','UUID','--mountpoint',DATA)=='3e8ac4e8-7770-456d-9e89-2ec5dd405fa8'
    assert shutil.disk_usage(DATA).free>2*1024**3
    commit=verify_source(SOURCE,'HEAD')
    link,unit,port,db,html=LANES[lane]
    previous=Path(link).resolve(strict=True)
    assert Path('/proc',fb.show(unit,'MainPID'),'cwd').resolve()==previous, 'owner_release_mismatch'
    names=json.loads(BASELINE.read_text())[lane]
    for name,digest in names.items():
        assert release.sha(previous/name)==digest, 'runtime_drift:'+lane+'/'+name
    folder.mkdir(parents=True,exist_ok=False)
    folder.chmod(0o755)
    candidate=folder/'candidate'
    candidate.mkdir()
    release.run('cp','-a','--reflink=auto',str(previous)+'/.',candidate,timeout=180)
    info=dict(platform=lane,commit=commit,source=str(SOURCE),previous=str(previous),candidate=str(candidate),
              previous_image=prior.runtime_image(previous),files={},static={},status='prepared',
              config_before=config_digest(db,lane))
    for name,digest in names.items():
        raw=(SOURCE/name).read_bytes()
        compile(raw,name,'exec')
        target=private_path(candidate,name)
        atomic(target,raw)
        info['files'][name]={'before':digest,'after':release.sha(target)}
    name='static/'+html
    target=private_path(candidate,name)
    atomic(target,patch_html(target.read_bytes()))
    info['files'][name]={'before':release.sha(previous/name),'after':release.sha(target)}
    tests(candidate,folder,lane)
    with closing(sqlite3.connect(Path(db).as_uri()+'?mode=ro',uri=True,timeout=10)) as src:
        # Pin one WAL snapshot. Without a read transaction, each intervening
        # publisher commit can restart the incremental backup at page one.
        src.execute('BEGIN')
        src.execute('SELECT rootpage FROM sqlite_master LIMIT 1').fetchone()
        target=folder/'ledger-before.sqlite3'
        target.touch(mode=0o600)
        with closing(sqlite3.connect(target)) as dst:
            src.backup(dst,pages=512,sleep=.05)
            assert dst.execute('PRAGMA quick_check').fetchone()[0]=='ok'
        src.rollback()
    for root in [Path('/usr/share/nginx/html'),Path('/root/drama_material_service/static')]:
        path=(root/html).resolve()
        if str(path) in info['static']:continue
        idx=len(info['static']);old=folder/('static-'+str(idx)+'.before');new=folder/('static-'+str(idx)+'.after')
        old.write_bytes(path.read_bytes());new.write_bytes(patch_html(old.read_bytes()))
        info['static'][str(path)]={'before':release.sha(old),'after':release.sha(new),'backup':str(old),'next':str(new)}
    info['candidate_image']=prior.runtime_image(candidate)
    prior.verify_images(info)
    save(folder/'manifest.json',info)
    return info


def switch_legacy(folder,info,reverse):
    link,unit,port,db,_=LANES['legacy_x']
    action='rollback' if reverse else 'apply'
    before=folder/(action+'-schedulers-before.json')
    release.run(sys.executable,release.HEALTH,'snapshot','--lane','x','--output',before)
    trigger='x-auto-post-scheduler.timer'
    state=fb.show(trigger)
    original=Path(link).resolve()
    destination=Path(info['previous' if reverse else 'candidate'])
    pid=fb.show(unit,'MainPID')
    stopped=False
    try:
        if state=='active':release.run('systemctl','stop',trigger)
        # This existing HTTP server has SIGTERM shutdown and block_on_close=True.
        # Stop admission, then let accepted work finish; never kill/reset a task.
        stopped=True
        release.run('systemctl','stop','--no-block',unit)
        while fb.show(unit,'MainPID')!='0' or fb.show(unit)=='deactivating':
            time.sleep(.5)
        assert Path(link).resolve()==original, 'release_changed_during_drain'
        prior.verify_images(info)
        tmp=Path(link).with_name('current.mobo-social-next')
        tmp.symlink_to(destination);tmp.replace(link)
        release.run('systemctl','start',unit)
        release.health(port)
        assert Path('/proc',fb.show(unit,'MainPID'),'cwd').resolve()==destination
        save(folder/(action+'-owner.json'),dict(old_pid=pid,new_pid=fb.show(unit,'MainPID'),runtime=str(destination)))
    finally:
        if stopped and fb.show(unit,'MainPID')=='0':
            release.run('systemctl','start',unit)
        if state=='active':release.run('systemctl','start',trigger)
        release.run(sys.executable,release.HEALTH,'restore','--baseline',before,'--wait-seconds','25',
                    '--output',folder/(action+'-schedulers-after.json'))
    info['status']='rolled_back' if reverse else 'active'
    save(folder/'manifest.json',info)


def apply(folder,lane,reverse=False):
    info=json.loads((folder/'manifest.json').read_text())
    assert info['platform']==lane
    link,unit,port,db,_=LANES[lane]
    assert Path(link).resolve()==Path(info['candidate' if reverse else 'previous']), 'preserve_later_release'
    prior.verify_images(info)
    for path,row in info['static'].items():
        assert release.sha(path)==row['after' if reverse else 'before'], 'preserve_later_static_edit'
    if lane=='fb':
        original=fb.native_active
        fb.native_active=owner_active
        try:release.activate('fb',folder,reverse,defer_plan_read=False)
        finally:fb.native_active=original
    elif lane=='x':
        prior.switch_x(folder,info,reverse)
        release.publish_static(info,reverse)
    else:
        switch_legacy(folder,info,reverse)
        release.publish_static(info,reverse)
    info=json.loads((folder/'manifest.json').read_text())
    destination=Path(info['previous' if reverse else 'candidate'])
    assert Path(link).resolve()==destination
    assert Path('/proc',fb.show(unit,'MainPID'),'cwd').resolve()==destination
    release.health(port)
    for name,row in info['files'].items():
        assert release.sha(destination/name)==row['before' if reverse else 'after']
    info['config_unchanged']=config_digest(db,lane)==info['config_before']
    info['verified_at']=prior.now()
    save(folder/'manifest.json',info)
    return info


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('action',choices=['stage','apply','rollback'])
    p.add_argument('--lane',choices=list(LANES),required=True)
    p.add_argument('--folder',type=Path,required=True)
    args=p.parse_args();folder=args.folder.resolve()
    assert folder.is_relative_to(DATA)
    info=stage(folder,args.lane) if args.action=='stage' else apply(folder,args.lane,args.action=='rollback')
    print(json.dumps({k:info.get(k) for k in ['platform','commit','status','config_unchanged','verified_at']}),flush=True)
