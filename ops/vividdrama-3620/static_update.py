"""Install only the small-probe transfer update over 7d577fa1, without restarting anything."""
import hashlib
import importlib.util
import json
from pathlib import Path
import subprocess
import sys

REPO = Path(__file__).resolve().parents[2]
BACKUP = REPO.parent / "static-backup"
spec = importlib.util.spec_from_file_location("release", REPO / "ops/youtube-channel-pool-20261214/deploy.py")
installer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(installer)
EXPECTED = {
    "vividdrama-transfer.js": "18d025380b202f900195fd936a6b9ce60fc2abd37b992763073680a819765073",
    "vividdrama-library.js": "d8a097d1caa41fb22c186a100b354fe6074f5cc4529751bf879ed271dc713889",
    "vividdrama-library.html": "58cb2adb59a4519595c3dc557073a1bc072790084a3b8693c48ee28be0afa834"
}


def run(action):
    if action not in ("apply","rollback"):
        raise ValueError("Use apply or rollback")
    if installer.run("findmnt","-n","-o","UUID","/mnt/data-disk") != "3e8ac4e8-7770-456d-9e89-2ec5dd405fa8":
        raise RuntimeError("Check data disk")
    targets = []
    for name, previous in EXPECTED.items():
        data = subprocess.check_output(["git","-C",str(REPO),"show","HEAD:static/"+name])
        after = hashlib.sha256(data).hexdigest()
        for group, root in (("runtime",installer.MAIN/"static"), ("nginx",installer.WEB)):
            path = root/name
            if path.is_symlink() or installer.sha(path) not in ([previous] if action=="apply" else [previous,after]):
                raise RuntimeError("Concurrent change: "+str(path))
            targets.append((path,BACKUP/(group+"-"+name),previous,after,data))
    manifest = dict(commit=installer.run("git","-C",REPO,"rev-parse","HEAD"),
                    entries=[dict(path=str(p),backup=str(b),before=x,after=y) for p,b,x,y,_ in targets])
    if action=="apply":
        BACKUP.mkdir(mode=0o700)
        for path,backup,before,after,data in targets:
            backup.write_bytes(path.read_bytes())
            if installer.sha(backup)!=before:
                raise RuntimeError("Backup mismatch")
        (BACKUP/"manifest.json").write_text(json.dumps(manifest,indent=2))
    else:
        if json.loads((BACKUP/"manifest.json").read_text())!=manifest:
            raise RuntimeError("Use the original release for rollback")
        targets.reverse()
    for path,backup,before,after,data in targets:
        if installer.sha(backup)!=before:
            raise RuntimeError("Backup mismatch")
        if action=="rollback":
            before,after,data=after,before,backup.read_bytes()
        current=installer.sha(path)
        if current==after:
            continue
        if current!=before:
            raise RuntimeError("Concurrent change: "+str(path))
        installer.atomic(path,data,path)
        if installer.sha(path)!=after:
            raise RuntimeError("Hash mismatch: "+str(path))
    print(action,manifest["commit"],len(targets),"verified static files")


if __name__=="__main__":
    run(sys.argv[1])
