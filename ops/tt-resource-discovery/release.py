"""Activate a staged GitHub release, or restore the precise files and links it replaced."""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from urllib.request import urlopen

BASE=Path('/mnt/data-disk/tt-resource-discovery')
REPO=Path(__file__).resolve().parents[2]
SYSTEM=Path('/etc/systemd/system')
NGINX=Path('/etc/nginx')
READER='tt-resource-discovery.service'
TIMER='tt-resource-discovery-build.timer'


def run(*args):
    return subprocess.run(list(map(str,args)),check=True)


def output(*args):
    return subprocess.check_output(list(map(str,args)),text=True).strip()


def switch(link,target):
    tmp=link.with_name(link.name+'.next')
    tmp.unlink(missing_ok=True)
    tmp.symlink_to(target)
    tmp.replace(link)


def atomic_copy(src,dst):
    dst.parent.mkdir(parents=True,exist_ok=True)
    tmp=dst.with_name(dst.name+'.tt-discovery-new')
    shutil.copy2(src,tmp)
    os.replace(tmp,dst)


def files():
    table={NGINX/'default.d'/n:REPO/'deploy/nginx'/n for n in
           ('tt-drama-search.conf','tt-drama-code-search.conf','tt-resource-discovery.conf')}
    table[NGINX/'conf.d/tt-resource-discovery-map.conf']=REPO/'deploy/nginx/tt-resource-discovery-map.conf'
    for name in (READER,TIMER,'tt-resource-discovery-build.service'):
        table[SYSTEM/name]=REPO/'deploy'/name
    table[SYSTEM/'tt-landing-collect.service.d/tt-resource-rank.conf']=REPO/'ops/tt-resource-discovery/collector.conf'
    return table


def state(unit, flag):
    return subprocess.run(['systemctl',flag,'--quiet',unit]).returncode==0


def rollback(backup):
    data=json.loads((backup/'before.json').read_text())
    for unit in (TIMER,READER):
        if not data['units'][unit]['enabled']:
            subprocess.run(['systemctl','disable',unit],check=False)
        if not data['units'][unit]['active']:
            subprocess.run(['systemctl','stop',unit],check=False)
    for dest,copy in data['files'].items():
        path=Path(dest)
        if copy:
            atomic_copy(backup/copy,path)
        else:
            path.unlink(missing_ok=True)
    for name,target in data['links'].items():
        if target:
            switch(BASE/name,Path(target))
    run('systemctl','daemon-reload')
    for unit in (READER,TIMER):
        if data['units'][unit]['active']:
            run('systemctl','restart',unit)
        if data['units'][unit]['enabled']:
            run('systemctl','enable',unit)
    run('nginx','-t')
    run('systemctl','reload','nginx')
    print('Restored',backup,flush=True)


def activate(version):
    if not re.fullmatch('[a-f0-9]{24}',version):
        raise ValueError('Invalid snapshot version')
    snapshot=BASE/'snapshots'/version
    manifest=json.loads((snapshot/'manifest.json').read_text())
    if manifest['version']!=version or not (snapshot/'html/en.html').is_file():
        raise RuntimeError('Invalid candidate')
    commit=output('git','-C',REPO,'rev-parse','HEAD')
    if not output('git','-C',REPO,'branch','-r','--contains',commit):
        raise RuntimeError('GitHub commit not found')
    backup=BASE/'backups'/(datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')+'-'+commit[:10])
    backup.mkdir(parents=True)
    table=files()
    originals={}
    for n,(dst,src) in enumerate(table.items()):
        filename='file-'+str(n) if dst.exists() else ''
        if filename:
            shutil.copy2(dst,backup/filename)
        originals[str(dst)]=filename
        if dst.name in ('tt-drama-code-search.conf','tt-drama-search.conf'):
            before=dst.read_text()
            reference='alias /usr/share/nginx/html/tt-drama-code-locales/$tt_drama_code_locale.html;'
            change='root /mnt/data-disk/tt-resource-discovery/current/html;\n    try_files /$tt_discovery_lang.html /other.html =503;'
            upgraded=before.replace(reference,change)
            if 'https://static-v10.mydramawave.com data:' not in upgraded:
                upgraded=upgraded.replace('https://static-v2.mydramawave.com data:',
                    'https://static-v2.mydramawave.com https://static-v10.mydramawave.com data:',1)
            if upgraded!=src.read_text():
                raise RuntimeError(f'Concurrent Nginx change in {dst}')
    manifest=dict(commit=commit,snapshot=version,files=originals,
                  units={u:dict(active=state(u,'is-active'),enabled=state(u,'is-enabled')) for u in (READER,TIMER)},
                  links={n:str((BASE/n).resolve()) if (BASE/n).is_symlink() else '' for n in ('code','current')})
    (backup/'before.json').write_text(json.dumps(manifest,indent=2))
    print('BACKUP',backup,flush=True)
    try:
        switch(BASE/'code',REPO)
        switch(BASE/'current',snapshot)
        for dst,src in table.items():
            atomic_copy(src,dst)
        run('nginx','-t')
        run('systemctl','daemon-reload')
        run('systemctl','enable',READER)
        run('systemctl','restart',READER)
        import time
        for attempt in range(12):
            try:
                with urlopen('http://127.0.0.1:18947/api/public/tt-discovery/search?lang=en&q=drama&mode=suggest',timeout=3) as response:
                    assert json.load(response)['version']==version
                break
            except OSError:
                if attempt==11:
                    raise
                time.sleep(.5)
        run('systemctl','enable','--now',TIMER)
        run('systemctl','reload','nginx')
        print('ACTIVE',commit,version,flush=True)
    except BaseException:
        rollback(backup)
        raise


if __name__=='__main__':
    command,value=sys.argv[1:]
    if command=='activate':
        activate(value)
    elif command=='rollback':
        path=Path(value).resolve()
        if path.parent!=(BASE/'backups').resolve():
            raise ValueError('Unknown backup path')
        rollback(path)
    else:
        raise ValueError('Expected activate or rollback')
