"""Overlay only affected CPU modules; never restart income or publishing work."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import shutil
import subprocess

BASE = Path('/mnt/data-disk/fb-profile-repair-20261201')
SYSTEM = Path('/etc/systemd/system')
DROP = 'zzzzzz-fb-profile-rules-20261201.conf'
UNITS = {'writer':'fb-page-portrait-refresh.service', 'exporter':'fb-page-v2-catalog-export.service'}
COMMON = ['features/fb_profile_rules', 'features/fb_page_portrait/same_drama.py']
FILES = {'writer':['features/fb_page_portrait/classification.py',
                   'features/fb_page_portrait/reclassify.py',
                   'features/fb_page_portrait/rebuild_classification.py'],
         'exporter':['features/fb_page_assignment_v2/snapshot.py']}


def system(*args):
    return subprocess.check_output(['systemctl',*args],text=True).strip()


def stage(source, sha):
    source=Path(source).resolve()
    folder=BASE/sha
    if source != folder/'source' or len(sha)!=40 or not all(c in '0123456789abcdef' for c in sha):
        raise ValueError('invalid_release')
    if (folder/'staged.json').exists():
        return
    if subprocess.check_output(['findmnt','-n','-o','UUID','--target',str(BASE)],text=True).strip() != '3e8ac4e8-7770-456d-9e89-2ec5dd405fa8':
        raise RuntimeError('data_disk_changed')
    originals, hashes = {}, {}
    for role,unit in UNITS.items():
        live=Path(system('show','--value','-p','WorkingDirectory',unit)).resolve()
        originals[role]=str(live)
        (folder/(role+'.unit.before')).write_text(system('cat',unit)+'\n')
        shutil.copytree(live,folder/role,symlinks=True,ignore=shutil.ignore_patterns('__pycache__','.git'))
        for name in COMMON+FILES[role]:
            src,dst=source/name,folder/role/name
            if src.is_dir():
                shutil.copytree(src,dst,dirs_exist_ok=True)
                paths=[p for p in src.rglob('*') if p.is_file()]
            else:
                dst.parent.mkdir(parents=True,exist_ok=True)
                shutil.copy2(src,dst);paths=[src]
            for path in paths:
                relative=str(path.relative_to(source))
                digest=hashlib.sha256(path.read_bytes()).hexdigest()
                if hashlib.sha256((folder/role/relative).read_bytes()).hexdigest()!=digest:
                    raise RuntimeError('overlay_hash_mismatch')
                hashes[relative]=digest
    state=dict(sha=sha,originals=originals,source_hashes=hashes,at=datetime.now(timezone.utc).isoformat())
    (folder/'staged.json').write_text(json.dumps(state,indent=2))
    print(json.dumps(state))


def activate(folder):
    state=json.loads((folder/'staged.json').read_text())
    configs={}
    for role,unit in UNITS.items():
        if system('show','--value','-p','WorkingDirectory',unit)!=state['originals'][role]:
            raise RuntimeError('runtime_changed_since_staging')
        configs[str(SYSTEM/(unit+'.d')/DROP)]='[Service]\nWorkingDirectory='+str(folder/role)+'\n'
    configs[str(SYSTEM/'fb-freereels-audience-sync.service')]='''[Unit]
Description=Refresh exact own-product FreeReels audience records
After=network-online.target
[Service]
Type=oneshot
WorkingDirectory='''+str(folder/'writer')+'''
ExecStart=/usr/bin/python3 -B -m features.fb_profile_rules.free_reels
Environment=PYTHONUNBUFFERED=1
Nice=10
CPUQuota=50%
MemoryMax=512M
TimeoutStartSec=15min
'''
    configs[str(SYSTEM/'fb-freereels-audience-sync.timer')]='''[Unit]
Description=Refresh FreeReels audience classification
[Timer]
OnBootSec=2min
OnUnitInactiveSec=15min
Unit=fb-freereels-audience-sync.service
[Install]
WantedBy=timers.target
'''
    saved={name:Path(name).read_text() if Path(name).exists() else None for name in configs}
    if (folder/'config.before.json').exists():
        raise RuntimeError('deployment_already_activated')
    for name,value in saved.items():
        if value is not None and not (str(BASE) in value or name.endswith('.timer')):
            raise RuntimeError('unowned_configuration_exists')
    (folder/'config.before.json').write_text(json.dumps(saved))
    for name,value in configs.items():
        path=Path(name);path.parent.mkdir(parents=True,exist_ok=True);path.write_text(value)
    system('daemon-reload')
    system('enable','--now','fb-freereels-audience-sync.timer')
    (folder/'activated.json').write_text(json.dumps(dict(at=datetime.now(timezone.utc).isoformat(),configs=configs)))
    print('Activated next-run writer/exporter source; no running income or ad service interrupted.')


def rollback(folder):
    saved=json.loads((folder/'config.before.json').read_text())
    deployed=json.loads((folder/'activated.json').read_text())['configs']
    for name,expected in deployed.items():
        if Path(name).read_text()!=expected:raise RuntimeError('later_configuration_detected')
    if saved[str(SYSTEM/'fb-freereels-audience-sync.timer')] is None:
        system('disable','--now','fb-freereels-audience-sync.timer')
    for name,value in saved.items():
        if value is None:Path(name).unlink()
        else:Path(name).write_text(value)
    system('daemon-reload')
    print('Restored code configuration; retained current portraits, FreeReels cache, receipts and business history.')


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('action',choices=['stage','activate','rollback'])
    p.add_argument('folder',type=Path);p.add_argument('--sha');a=p.parse_args()
    folder=a.folder.resolve()
    if a.action=='stage':stage(folder,a.sha)
    else:
        if folder.parent!=BASE:raise ValueError('invalid_deployment_folder')
        (activate if a.action=='activate' else rollback)(folder)
