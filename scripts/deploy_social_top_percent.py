"""GitHub-first, exact live overlay; restart only FB owner and current X tag Auto."""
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
import tempfile
import time

SRC = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(SRC))
DATA = Path('/mnt/data-disk')
HEALTH = '/opt/publish-scheduler-health/current/scripts/publish_scheduler_health.py'
LANES = {
    'fb':('/opt/fb-auto-post/current','fb-auto-post-service.service',18835,
          '/mnt/data-disk/fb-auto-post-publisher/fb-auto-post.sqlite3','fb-auto-publish-template.html'),
    'x':('/opt/x-tag-publisher/current','x-tag-auto.service',18843,
         '/mnt/data-disk/x-tag-publisher/auto/x-auto-post.sqlite3','x-tag-auto-publish-template.html'),
}
COMMON=['features/social_material_effects/'+n+'.py' for n in ('selection','data','window','percentile')]
FILES={'fb':COMMON+['features/fb_auto_posts/'+n+'.py' for n in ('validation','repositories','catalog_plan','moboreels','social_population','page_caption','languages')],
       'x':COMMON+['features/x_auto_posts/'+n+'.py' for n in ('selector','publisher','validation')]+['features/x_material_effects/selection.py','features/x_tag_publish/selection.py']}
BASELINE=SRC/'ops/social-top-percent-20261201/baseline.json'


def run(*args,timeout=60):
    return subprocess.check_output(list(map(str,args)),text=True,timeout=timeout).strip()


def sha(p):
    p=Path(p)
    return hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else ''


def save(p,value):
    Path(p).write_text(json.dumps(value,indent=2,ensure_ascii=False)+'\n')


def atomic(p,content):
    p=Path(p);p.parent.mkdir(parents=True,exist_ok=True)
    old=p.stat() if p.exists() else None
    with tempfile.NamedTemporaryFile(dir=p.parent,delete=False) as f:
        f.write(content);temp=Path(f.name)
    temp.chmod(old.st_mode & 0o7777 if old else 0o644)
    if old:os.chown(temp,old.st_uid,old.st_gid)
    temp.replace(p)


def config_digest(db,lane):
    with closing(sqlite3.connect(Path(db).as_uri()+'?mode=ro',uri=True)) as conn:
        table='fb_auto_template_version' if lane=='fb' else 'x_auto_template_version'
        rows=conn.execute('SELECT template_id,version,config_json FROM '+table+' ORDER BY 1,2').fetchall()
    return hashlib.sha256(json.dumps(rows,ensure_ascii=False).encode()).hexdigest()


def stage(folder):
    assert DATA.is_mount() and run('findmnt','-rn','-o','UUID','--mountpoint',DATA)=='3e8ac4e8-7770-456d-9e89-2ec5dd405fa8'
    assert shutil.disk_usage(DATA).free > 2*1024**3, 'insufficient_stage_space'
    assert not run('git','-C',SRC,'status','--porcelain','--untracked-files=no')
    commit=run('git','-C',SRC,'rev-parse','HEAD')
    assert run('git','-C',SRC,'branch','-r','--contains',commit),'pushed_commit_required'
    baseline=json.loads(BASELINE.read_text())
    # Check all target files before creating the release or backups.
    for lane,names in FILES.items():
        root=Path(LANES[lane][0])
        for name in names:
            assert sha(root/name)==baseline[lane].get(name,''),'runtime_drift:'+lane+'/'+name
    folder.mkdir(parents=True,exist_ok=False)
    # Code must be readable by the original service users; ledger backups stay 0600.
    folder.chmod(0o755)
    manifest=dict(commit=commit,source=str(SRC),lanes={},assets=[],status='prepared')
    for lane,names in FILES.items():
        link,unit,port,db,html=LANES[lane];old=Path(link).resolve()
        candidate=folder/('candidate-'+lane);candidate.mkdir()
        run('cp','-a','--reflink=auto',str(old)+'/.',candidate,timeout=180)
        changed={}
        for name in names:
            target=candidate/name
            if target.parent.is_symlink():
                parent=target.parent;source=parent.resolve();parent.unlink();shutil.copytree(source,parent,symlinks=True)
            if target.is_symlink():target.unlink()
            assert target.resolve().is_relative_to(candidate),'source_symlink_escape'
            raw=(SRC/name).read_bytes();compile(raw,name,'exec');atomic(target,raw)
            changed[name]=dict(before=sha(old/name),after=sha(target))
        static=candidate/'static'
        if static.is_symlink():
            previous=static.resolve();static.unlink();shutil.copytree(previous,static,symlinks=True)
        for name in ('x-effect-fields.js',html):
            target=static/name
            raw=(SRC/'static'/name).read_bytes() if name.endswith('.js') else patch_html(target.read_bytes())
            if target.is_symlink():target.unlink()
            atomic(target,raw)
        manifest['lanes'][lane]=dict(previous=str(old),candidate=str(candidate),files=changed,
                                    config_before=config_digest(db,lane),unit=unit,status='prepared')
        with closing(sqlite3.connect(Path(db).as_uri()+'?mode=ro',uri=True)) as source, closing(sqlite3.connect(folder/('ledger-before-'+lane+'.sqlite3'))) as dest:
            source.backup(dest)
        (folder/('ledger-before-'+lane+'.sqlite3')).chmod(0o600)
    for root in (Path('/usr/share/nginx/html'),Path('/root/drama_material_service/static')):
        for name in ('x-effect-fields.js',LANES['fb'][4],LANES['x'][4]):
            path=(root/name).resolve()
            if any(row['path']==str(path) for row in manifest['assets']):continue
            before=path.read_bytes()
            after=(SRC/'static'/name).read_bytes() if name.endswith('.js') else patch_html(before)
            if name.endswith('.js'):
                assert hashlib.sha256(before).hexdigest() in {baseline['fb']['static/x-effect-fields.js'],baseline['x']['static/x-effect-fields.js']},'shared_asset_drift'
            idx=len(manifest['assets']);(folder/f'asset-{idx}.before').write_bytes(before)
            (folder/f'asset-{idx}.after').write_bytes(after)
            manifest['assets'].append(dict(path=str(path),id=idx,before=sha(path),after=hashlib.sha256(after).hexdigest()))
    save(folder/'manifest.json',manifest)
    print(json.dumps(dict(status='prepared',commit=commit,folder=str(folder))),flush=True)


def patch_html(raw):
    result,count=re.subn(rb'x-effect-fields\.js\?v=[^"\s]+',b'x-effect-fields.js?v=20261201-percent1',raw)
    assert count==1,'effect_asset_reference_missing'
    return result


def point(link,dest):
    link=Path(link);tmp=link.with_name('current.percent-next')
    if tmp.is_symlink():tmp.unlink()
    tmp.symlink_to(dest);tmp.replace(link)


def verify_runtime(lane,row,reverse=False):
    root=Path(LANES[lane][0])
    assert str(root.resolve())==row['candidate' if reverse else 'previous'],'later_release:'+lane
    for name,record in row['files'].items():
        assert sha(root/name)==record['after' if reverse else 'before'],'later_edit:'+lane+'/'+name


def switch(folder,lane,reverse=False):
    info=json.loads((folder/'manifest.json').read_text());row=info['lanes'][lane]
    action='rollback' if reverse else 'apply'
    verify_runtime(lane,row,reverse)
    link,unit,port,db,_=LANES[lane]
    if reverse:
        # Old code cannot honor newly saved percentage rules. Do not silently
        # widen selection on rollback; historical/frozen facts are never edited.
        with closing(sqlite3.connect(Path(db).as_uri()+'?mode=ro',uri=True)) as conn:
            table='fb_auto_template' if lane=='fb' else 'x_auto_template'
            version='current_version'
            rows=conn.execute(f'SELECT v.config_json FROM {table} t JOIN {table}_version v ON v.template_id=t.id AND v.version=t.{version}').fetchall()
            from features.social_material_effects.percentile import enabled
            assert not any(enabled(json.loads(r[0])) for r in rows),'percentage_templates_need_compatible_rollback'
    before=folder/(action+'-schedulers-before-'+lane+'.json')
    run(sys.executable,HEALTH,'snapshot','--lane',lane,'--output',before)
    pid=run('systemctl','show',unit,'-p','MainPID','--value')
    target=row['previous' if reverse else 'candidate']
    point(link,target)
    try:
        if lane=='fb':
            from scripts.deploy_hit_drama_launch_window import restart_fb
            restart_fb(folder,action)
        else:
            assert run('systemctl','show',unit,'-p','TimeoutStopUSec','--value')=='infinity','graceful_x_drain_required'
            run('systemctl','restart','--no-block',unit)
        row.update(status=action+'_requested',previous_pid=pid,requested_action=action)
        save(folder/'manifest.json',info)
    except Exception:
        if run('systemctl','show',unit,'-p','MainPID','--value')==pid and run('systemctl','is-active',unit)=='active':
            point(link,row['candidate' if reverse else 'previous'])
        raise
    finally:
        # Also restore triggers if the attempted safe switch could not drain.
        run(sys.executable,HEALTH,'restore','--baseline',before,'--wait-seconds','25',
            '--output',folder/(action+'-schedulers-after-'+lane+'.json'))
    print(json.dumps(dict(lane=lane,status=row['status'],previous_pid=pid)),flush=True)


def verify(folder):
    info=json.loads((folder/'manifest.json').read_text())
    for lane,row in info['lanes'].items():
        action=row.get('requested_action','apply');reverse=action=='rollback'
        link,unit,port,db,_=LANES[lane]
        assert run('systemctl','is-active',unit)=='active','restart_pending:'+lane
        pid=run('systemctl','show',unit,'-p','MainPID','--value')
        assert pid!=row.get('previous_pid'),'old_process:'+lane
        assert str(Path('/proc',pid,'cwd').resolve())==row['previous' if reverse else 'candidate'],'process_wrong_release:'+lane
        run('curl','--max-time','8','-fsS',f'http://127.0.0.1:{port}/health')
        for name,record in row['files'].items():
            assert sha(Path(link)/name)==record['before' if reverse else 'after'],'installed_hash_mismatch'
        row['config_unchanged']=config_digest(db,lane)==row['config_before']
        row['status']='rolled_back' if reverse else 'active'
        run(sys.executable,HEALTH,'restore','--baseline',folder/(action+'-schedulers-before-'+lane+'.json'),
            '--wait-seconds','25','--output',folder/(action+'-schedulers-after-'+lane+'.json'))
    reversed_lanes=[row.get('requested_action')=='rollback' for row in info['lanes'].values()]
    assert len(set(reversed_lanes))==1,'mixed_activation_do_not_publish_controls'
    side='before' if all(reversed_lanes) else 'after'
    for row in info['assets']:
        assert sha(row['path']) in (row['before'],row['after']),'later_static_edit'
        atomic(row['path'],(folder/f"asset-{row['id']}.{side}").read_bytes())
    info['status']='rolled_back' if side=='before' else 'active';save(folder/'manifest.json',info)
    print(json.dumps(dict(status=info['status'],commit=info['commit'],
        config_unchanged={k:v['config_unchanged'] for k,v in info['lanes'].items()},real_test_posts=0)),flush=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=('stage','fb','x','verify','rollback-fb','rollback-x'))
    parser.add_argument('folder',type=Path)
    args=parser.parse_args();folder=args.folder.resolve()
    assert folder.is_relative_to(DATA),'data_disk_folder_required'
    if args.action=='stage':stage(folder)
    elif args.action=='verify':verify(folder)
    else:switch(folder,args.action.split('-')[-1],args.action.startswith('rollback'))
