"""Scoped release/rollback. The event ledger and live publication stores are never reverted."""
import argparse
import grp
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess

SOURCE = Path(__file__).resolve().parents[1]
ROOT = Path('/mnt/data-disk/tt-landing-analytics')
WEB = Path('/usr/share/nginx/html')
MAIN = Path('/root/drama_material_service/static')
NGINX = Path('/etc/nginx/default.d/tt-landing-analytics.conf')
CURRENT = ROOT/'current'
ORIGINAL = {'social-analytics.html':'f0ec6d876b43ca9be5c28f2b5e1ca9f6f2947647a235e21c2a5ea12603c3348f',
            'social-analytics.js':'a7e56cfe877aba8d4f5da1a0af5bca30a81a2c644b6dbed35655b52ba6d8ca54'}
UNITS = ['tt-landing-collect.service','tt-landing-collect.timer','tt-landing-report.service']


def run(*args):
    subprocess.run([str(i) for i in args], cwd=SOURCE, check=True)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def digest(path):
    return sha(Path(path).read_bytes()) if Path(path).is_file() else None


def copy(src,dst):
    target=Path(dst)
    tmp=target.with_name('.'+target.name+'.tt-landing-new')
    shutil.copy2(src,tmp)
    os.replace(tmp,target)


def plan():
    script, = (SOURCE/'static/tt-drama-code-assets').glob('tt-drama-code-search.*.js')
    result=[(script, WEB/'tt-drama-code-assets'/script.name, None)]
    for p in (SOURCE/'static/tt-drama-code-locales').glob('*.html'):
        old = p.read_bytes().replace(script.name.encode(),b'tt-drama-code-search.45ea9a9af6ac.js')
        assert old != p.read_bytes()
        result.append((p, WEB/'tt-drama-code-locales'/p.name, sha(old)))
    for name in ('tt-landing-report.js','tt-landing-report.css','social-analytics.js','social-analytics.html'):
        for dest in (WEB,MAIN):
            result.append((SOURCE/'static'/name, dest/name, ORIGINAL.get(name)))
    result.append((SOURCE/'deploy/nginx'/NGINX.name,NGINX,None))
    for unit in UNITS:
        result.append((SOURCE/'deploy'/unit,Path('/etc/systemd/system')/unit,None))
    return result


def stage(manifest, revision):
    if manifest.exists():
        assert json.loads(manifest.read_text())['revision']==revision
        return
    assert subprocess.check_output(['findmnt','-no','UUID','/mnt/data-disk'],text=True).strip()=='3e8ac4e8-7770-456d-9e89-2ec5dd405fa8'
    assert shutil.disk_usage(ROOT).free>512*1024**2
    if CURRENT.is_symlink():
        previous=CURRENT.resolve()
        original=ROOT/'deployments'/previous.name/'manifest.json'
        prior=values(original)
        items=[]
        for record in prior:
            item=dict(record)
            assert digest(item['path'])==item['new'], 'concurrent change: '+item['path']
            candidate=SOURCE/Path(item['source']).relative_to(previous)
            new=digest(candidate)
            assert new and (new==item['new'] or Path(item['path']).name=='tt-landing-collect.service'), 'unexpected web or API update'
            item.update(source=str(candidate),new=new)
            items.append(item)
        manifest.parent.mkdir(parents=True,exist_ok=True)
        manifest.write_text(json.dumps(dict(revision=revision,previous=str(previous),items=items),indent=2))
        print('Staged collector update; original rollback retained')
        return
    assert not CURRENT.exists(), 'existing release needs review'
    items=[]
    for src,dest,old in plan():
        existing=digest(dest)
        if existing==digest(src):
            continue
        assert existing==old, 'active source changed: '+str(dest)
        items.append(dict(source=str(src),path=str(dest),old=existing,new=digest(src),backup=str(manifest.parent/(str(len(items))+'.prev'))))
    assert len(list((SOURCE/'static/tt-drama-code-locales').glob('*.html')))==23
    manifest.parent.mkdir(parents=True,exist_ok=True)
    for item in items:
        if item['old']:
            shutil.copy2(item['path'],item['backup'])
    manifest.write_text(json.dumps(dict(revision=revision,items=items),indent=2))
    print('Staged',len(items),'file changes')


def values(manifest):
    record=json.loads(manifest.read_text())
    for item in record['items']:
        assert digest(item['source'])==item['new'] and (not item['old'] or digest(item['backup'])==item['old'])
        assert digest(item['path']) in (item['new'],item['old']), 'concurrent change: '+item['path']
    return record['items']


def set_tracking(action):
    run('/usr/bin/python3','-B','-m','features.tt_landing.collect',action)


def apply(manifest):
    stage_info=json.loads(manifest.read_text())
    if stage_info.get('previous'):
        previous=Path(stage_info['previous'])
        assert CURRENT.resolve()==previous
        previous_items=values(ROOT/'deployments'/previous.name/'manifest.json')
        prior={item['path']:item['new'] for item in previous_items}
        for item in stage_info['items']:
            assert digest(item['source'])==item['new'] and digest(item['path'])==prior[item['path']]
            if prior[item['path']]!=item['new']:
                copy(item['source'],item['path'])
        new_link=CURRENT.with_name('current.next')
        new_link.symlink_to(SOURCE,target_is_directory=True)
        os.replace(new_link,CURRENT)
        run('systemctl','daemon-reload')
        run('systemctl','start','tt-landing-collect.service')
        print('Updated collector and completed incremental run')
        return
    items=values(manifest)
    assert (ROOT/'events.sqlite3').is_file(), 'initial log projection required'
    if CURRENT.is_symlink():
        assert CURRENT.resolve()==SOURCE
    else:
        CURRENT.symlink_to(SOURCE,target_is_directory=True)
    os.chown(ROOT/'events.sqlite3',0,grp.getgrnam('nginx').gr_gid)
    os.chmod(ROOT/'events.sqlite3',0o640)
    # Add the handler, report assets and supported immutable JS before switching any entry page.
    pages=[]
    for item in items:
        if Path(item['path']).suffix=='.html' or Path(item['path']).name=='social-analytics.js':
            pages.append(item)
        else:
            copy(item['source'],item['path'])
    run('nginx','-t')
    run('systemctl','daemon-reload')
    run('systemctl','enable','--now','tt-landing-report.service','tt-landing-collect.timer')
    run('systemctl','is-active','tt-landing-report.service','tt-landing-collect.timer')
    run('systemctl','reload','nginx')
    for item in pages:
        copy(item['source'],item['path'])
    set_tracking('enable')
    print('TT landing analytics live')


def rollback(manifest):
    items=values(manifest)
    if CURRENT.is_symlink():
        assert CURRENT.resolve()==SOURCE, 'a later release is active'
    if (ROOT/'events.sqlite3').exists():
        set_tracking('disable')
    # Restore the entry pages first. Keep the immutable asset available to in-flight page loads.
    ordered=sorted(items,key=lambda i:0 if i['path'].endswith('.html') else 1)
    for item in ordered:
        if item['old']:
            copy(item['backup'],item['path'])
    for unit in ('tt-landing-collect.timer','tt-landing-report.service'):
        if (Path('/etc/systemd/system')/unit).exists():
            run('systemctl','disable','--now',unit)
    for item in ordered:
        path=Path(item['path'])
        if item['old'] is None and path.exists() and path.parent.name!='tt-drama-code-assets':
            path.unlink()
    run('nginx','-t')
    run('systemctl','reload','nginx')
    run('systemctl','daemon-reload')
    if CURRENT.is_symlink():
        CURRENT.unlink()
    print('Restored previous pages. Event ledger and receipts retained.')


if __name__=='__main__':
    p=argparse.ArgumentParser()
    p.add_argument('action',choices=['stage','apply','rollback','check-rollback'])
    action=p.parse_args().action
    revision=subprocess.check_output(['git','rev-parse','HEAD'],cwd=SOURCE,text=True).strip()
    manifest=ROOT/'deployments'/revision/'manifest.json'
    if action=='stage': stage(manifest,revision)
    elif action=='apply': apply(manifest)
    elif action=='rollback': rollback(manifest)
    else:
        values(manifest)
        print('Rollback sources and current versions verified')
