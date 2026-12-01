"""Switch only the CPU catalog exporter; preserve the running portrait writer."""
import argparse
import json
from pathlib import Path
import shutil
import subprocess
import time

UNIT='fb-page-v2-catalog-export.service'
TIMER='fb-page-v2-catalog-export.timer'
DROP=Path('/etc/systemd/system/'+UNIT+'.d/zzzzzzz-compact-catalog-20261201.conf')


def system(*args):return subprocess.check_output(['systemctl',*args],text=True).strip()


def install(source, folder, expected):
    live=Path(system('show','--value','-p','WorkingDirectory',UNIT)).resolve()
    if str(live)!=expected or DROP.exists():raise RuntimeError('exporter_baseline_changed')
    folder.mkdir(parents=True,exist_ok=False)
    (folder/'unit.before').write_text(system('cat',UNIT))
    shutil.copytree(live,folder/'exporter',symlinks=True,ignore=shutil.ignore_patterns('__pycache__','.git'))
    relative='features/fb_page_assignment_v2/snapshot.py'
    shutil.copy2(source/relative,folder/'exporter'/relative)
    (folder/'state.json').write_text(json.dumps(dict(previous=str(live),source=str(source))))
    DROP.write_text('[Service]\nWorkingDirectory='+str(folder/'exporter')+'\n')
    system('daemon-reload')
    print('Catalog exporter activated for next run; portrait and publishing services unchanged.')


def rollback(folder):
    if DROP.read_text()!='[Service]\nWorkingDirectory='+str(folder/'exporter')+'\n':
        raise RuntimeError('later_exporter_present')
    state=json.loads((folder/'state.json').read_text())
    active=system('is-active',TIMER)=='active'
    system('stop',TIMER)
    try:
        until=time.monotonic()+60
        while system('show','--value','-p','ActiveState',UNIT) in ('active','activating'):
            if time.monotonic()>until:raise RuntimeError('export_still_running_no_force_stop')
            time.sleep(.5)
        DROP.unlink();system('daemon-reload')
        # Retain the latest version and facts; only the transport encoding changes.
        subprocess.run(['/usr/bin/python3','-B',state['source']+'/ops/fb-page-v2/catalog_compat.py',
                        '/mnt/data-disk/fb-page-v2/catalog'],cwd=state['source'],
                       env=dict(__import__('os').environ,PYTHONPATH=state['source']),check=True)
    finally:
        if active:system('start',TIMER)
    print('Pull this legacy-encoded catalog to HK before rolling back its API code.')


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('action',choices=['install','rollback']);p.add_argument('folder',type=Path)
    p.add_argument('--source',type=Path);p.add_argument('--expected');a=p.parse_args()
    (install(a.source.resolve(),a.folder.resolve(),a.expected) if a.action=='install' else rollback(a.folder.resolve()))
