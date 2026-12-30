"""Apply only pinned per-runtime deltas to a private staging area."""
from pathlib import Path
import hashlib
import json
import os
import shutil
import subprocess
import sys
from contextlib import closing
import sqlite3

def digest(p):
    return hashlib.sha256(p.read_bytes()).hexdigest() if p.exists() else ''


base=Path(__file__).resolve().parent
manifest=json.loads((base/'manifest.json').read_text())
backup=base/'before'
after=base/'after'
here=base/'roots.json'


def stage():
    roots=dict(zip(('x','f','yt','site','pub'),[str(Path(p).resolve(strict=True)) for p in sys.argv[2:]]))
    assert len(roots)==5
    here.write_text(json.dumps(roots))
    for name,(old,new,delta) in manifest.items():
        lane,path=name.split('/',1)
        file=Path(roots[lane])/path
        assert not file.is_symlink() and digest(file)==old, str(file)+' base changed'
        dest=after/name
        dest.parent.mkdir(parents=True,exist_ok=True)
        if lane=='site':
            assert digest(Path(roots['yt'])/'static'/path)==old,name
        if old:
            (backup/name).parent.mkdir(exist_ok=True,parents=True)
            shutil.copy2(file,backup/name)
            shutil.copy2(file,dest)
            subprocess.run(['git','apply','--whitespace=nowarn','-p1',str(base/'diff'/delta)],cwd=after,check=True)
        else:
            assert not delta
            shutil.copyfile(base/dest.name,dest)
            dest.chmod(0o644)
        assert digest(dest)==new,name
        if name.endswith('.py'):
            compile(dest.read_bytes(),name,'exec')
    # Ephemeral copies of dependencies for non-publishing integration tests.
    for lane in ('x','pub','f','yt'):
        root=Path(roots[lane])
        subprocess.run(['cp','-an',str(root/'features'),str(after/lane)+'/'],check=True)
    print('staged',len(manifest),flush=True)


def locations(lanes):
    roots=json.loads(here.read_text())
    for name,item in manifest.items():
        lane,path=name.split('/',1)
        if lane in lanes:
            yield name,item,Path(roots[lane])/path
            if lane=='site':
                yield name,item,Path(roots['yt'])/'static'/path


def switch(back,lanes):
    source=backup if back else after
    entries=list(locations(lanes))
    for name,(old,new,_),p in entries:
        assert not p.is_symlink() and digest(p) in (old,new),str(p)+' diverged'
        assert digest(source/name)==(old if back else new),name
    for name,(old,new,_),p in sorted(entries,key=lambda e:(e[0].endswith('.html'),bool(e[1][0]))):
        target,prev=(old,new) if back else (new,old)
        if digest(p)==target:
            continue
        tmp=p.with_name(p.name+'.maiya-'+str(os.getpid()))
        assert not tmp.exists()
        if target:
            shutil.copy2(source/name,tmp)
            tmp.chmod((backup/name).stat().st_mode & 0o777 if old else 0o644)
            if p.exists():
                os.chown(tmp,p.stat().st_uid,p.stat().st_gid)
            assert digest(tmp)==target
            assert digest(p)==prev
            os.replace(tmp,p)
        else:
            assert back and digest(p)==prev
            p.unlink()
        assert digest(p)==target
    print('restored' if back else 'installed',lanes)


if __name__=='__main__':
    action=sys.argv[1]
    if action=='stage':
        stage()
    elif action in ('install','rollback'):
        switch(action=='rollback',sys.argv[2:])
    elif action=='check':
        for name,(old,new,_),p in locations(sys.argv[2:]):
            assert digest(p)==new,name
        print('verified',sys.argv[2:])
