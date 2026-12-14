"""Static channel picker release. Do not restart any publishing service."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import subprocess

from deploy import deploy

NAMES = ('youtube-global-pool.css','youtube-global-pool.js','youtube-channels.js','youtube-channels.html')
BASE = Path('/mnt/data-disk/youtube-global-pool-20261214/source')
PREVIOUS = '47512fd5cbe70d7c8c2384670c9a6dc83d92e98e'
ROOT = deploy.REPO
BACKUP = ROOT.parent/'backup'


def pinned(repo, name):
    return hashlib.sha256(subprocess.check_output(['git','-C',repo,'show','HEAD:static/'+name])).hexdigest()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('action',choices=['check','apply','rollback'])
    action = parser.parse_args().action
    if not ROOT.is_relative_to(Path('/mnt/data-disk')) or deploy.run('git','-C',BASE,'rev-parse','HEAD')!=PREVIOUS:
        raise RuntimeError('Inspect release baseline')
    entries = []
    version = deploy.run('git','-C',ROOT,'rev-parse','HEAD')
    for name in NAMES:
        old,new = pinned(BASE,name),pinned(ROOT,name)
        if deploy.sha(ROOT/'static'/name)!=new:
            raise RuntimeError('Source differs from Git')
        for prefix,folder in [('app',deploy.MAIN/'static'),('web',deploy.WEB)]:
            target = folder/name
            if target.is_symlink() or deploy.sha(target) not in ((old,new) if action=='rollback' else (old,)):
                raise RuntimeError('Live file changed: '+str(target))
            entries.append(dict(target=str(target),name=name,before=old,after=new,backup=prefix+'-'+name))
    record = dict(version=version,previous=PREVIOUS,entries=entries)
    if action=='check':
        print('Verified static targets',len(entries),version)
        return
    if action=='apply':
        BACKUP.mkdir(mode=0o700,exist_ok=False)
        for row in entries:
            shutil.copy2(row['target'],BACKUP/row['backup'])
        (BACKUP/'manifest.json').write_text(json.dumps(record,indent=2))
    if json.loads((BACKUP/'manifest.json').read_text())!=record:
        raise RuntimeError('Use the original staged commit')
    for row in entries:
        if deploy.sha(BACKUP/row['backup'])!=row['before']:
            raise RuntimeError('Backup mismatch')
    rollback = action=='rollback'
    for row in reversed(entries) if rollback else entries:
        target = Path(row['target'])
        current = deploy.sha(target)
        expected = row['before' if rollback else 'after']
        if current==expected:
            continue
        if current!=row['after' if rollback else 'before']:
            raise RuntimeError('Concurrent edit: '+str(target))
        source = BACKUP/row['backup'] if rollback else ROOT/'static'/row['name']
        deploy.atomic(target,source.read_bytes(),target)
        if deploy.sha(target)!=expected:
            raise RuntimeError('Static install failed: '+str(target))
    print(action,'verified',len(entries),version)


if __name__=='__main__':
    main()
