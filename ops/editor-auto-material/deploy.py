"""GitHub-first automatic material intake release; retain every business receipt."""
import argparse
from contextlib import closing
from datetime import datetime, timezone
import importlib.util
import json
from pathlib import Path
import sqlite3
import sys

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO/'ops/editor-performance'))
import deploy as editor

ROOT = Path('/mnt/data-disk/editor-auto-material-20261204')
FILES = ['video-editing-ai.html', 'video-editing-ai-studio.js', 'video-editing-ai-youtube-material.js']


def save(path, data):
    editor.atomic(path, json.dumps(data, indent=2).encode())
    path.chmod(0o600)


def cpu_switch(record, manifest, rollback=False):
    spec = importlib.util.spec_from_file_location('editor_cpu_switch', REPO/'ops/editor-gpu-cos/deploy.py')
    helper = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(helper)
    helper.switch(record, manifest, rollback)


def static_switch(record, folder, rollback=False):
    # Check all copies before writing any; preserve unrelated static assets.
    for item in record['files']:
        expected = folder/(item['after'] if rollback else item['before'])
        if Path(item['path']).read_bytes() != expected.read_bytes():
            raise RuntimeError('Concurrent static edit: '+item['path'])
    for item in record['files']:
        source = folder/(item['before'] if rollback else item['after'])
        editor.atomic(Path(item['path']), source.read_bytes())


def activate(manifest, rollback=False):
    record = json.loads(manifest.read_text())
    if rollback:
        # Both revisions read the same output/receipt schema. Do not restore DBs,
        # COS objects, leases or material IDs. Pending automatic intents remain.
        if record.get('static_active'):
            static_switch(record, manifest.parent, True)
            record['static_active'] = False
            save(manifest, record)
        cpu_switch(record, manifest, True)
    else:
        if editor.CURRENT.resolve() == Path(record['previous']):
            cpu_switch(record, manifest)
        elif editor.CURRENT.resolve() != Path(record['release']):
            raise RuntimeError('Concurrent editor release')
        record = json.loads(manifest.read_text())
        if not record.get('static_active'):
            static_switch(record, manifest.parent)
            record.update(static_active=True, state='active')
            save(manifest, record)
    print(json.dumps({'manifest':str(manifest), 'state':'rolled_back' if rollback else 'active'}))


def stage(repo, base, version):
    if editor.cmd('findmnt','-no','UUID','--target','/mnt/data-disk') != '3e8ac4e8-7770-456d-9e89-2ec5dd405fa8':
        raise RuntimeError('Data disk is unavailable')
    if editor.cmd('git','-C',repo,'rev-parse','HEAD') != version or editor.cmd('git','-C',repo,'status','--porcelain'):
        raise RuntimeError('Need a clean exact GitHub checkout')
    if not editor.cmd('git','-C',repo,'branch','-r','--contains',version):
        raise RuntimeError('Fetch the committed GitHub version first')
    previous = editor.CURRENT.resolve()
    if previous.name != base:
        raise RuntimeError('Concurrent editor release')
    changes = []
    for name in FILES:
        before, after = (editor.blob(repo, revision, 'static/'+name) for revision in (base,version))
        for dest in editor.STATIC:
            path = dest/name
            if path.read_bytes() != before:
                raise RuntimeError('Concurrent static edit: '+str(path))
            changes.append((path,before,after))
    folder = ROOT/'backups'/datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    folder.mkdir(parents=True,mode=0o700)
    with closing(sqlite3.connect(editor.DB.as_uri()+'?mode=ro',uri=True)) as source:
        with closing(sqlite3.connect(folder/'editor-before.sqlite3')) as target:
            source.backup(target)
    (folder/'editor-before.sqlite3').chmod(0o600)
    editor.ROOT = ROOT
    release = editor.prepare_release(repo,base,version,previous)
    record = dict(role='cpu',repo=str(repo),base=base,version=version,current=str(editor.CURRENT),
                  previous=str(previous),release=str(release),state='prepared',files=[],static_active=False,
                  before_pid=editor.cmd('systemctl','show',editor.UNIT,'-p','MainPID','--value'))
    for i,(path,before,after) in enumerate(changes):
        (folder/f'{i}.before').write_bytes(before)
        (folder/f'{i}.after').write_bytes(after)
        record['files'].append(dict(path=str(path),before=f'{i}.before',after=f'{i}.after',
                                    before_sha256=editor.sha(before),after_sha256=editor.sha(after)))
    manifest = folder/'manifest.json'
    save(manifest,record)
    print('prepared_manifest='+str(manifest),flush=True)
    return manifest


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=['install','resume','rollback'])
    parser.add_argument('--repo',type=Path,default=REPO)
    parser.add_argument('--base');parser.add_argument('--version');parser.add_argument('--manifest',type=Path)
    args=parser.parse_args()
    manifest=args.manifest
    if args.action=='install':
        manifest=stage(args.repo.resolve(),args.base,args.version)
    if manifest is None:
        parser.error('--manifest is required')
    activate(manifest,args.action=='rollback')


if __name__=='__main__':
    main()
