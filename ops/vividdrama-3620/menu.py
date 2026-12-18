"""Persist just the partner entry for pages running older cached QuickNav versions."""
import copy
import importlib.util
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
BACKUP = ROOT.parent / "navigation-backup"
spec = importlib.util.spec_from_file_location("release", ROOT/"ops/youtube-channel-pool-20261214/deploy.py")
release = importlib.util.module_from_spec(spec)
spec.loader.exec_module(release)
sys.path.insert(0, str(ROOT))
from features.vividdrama_library import KEY, ensure_navigation

TARGETS = {"runtime":release.MAIN/"static/navigation.json","public":release.WEB/"navigation.json"}


def update(original):
    tree = json.loads(original.decode("utf-8-sig"))
    groups = [g for g in tree if g.get("key")=="partner_libraries"]
    if len(groups)!=1 or not groups[0].get("items"):
        raise RuntimeError("Check live partner group before updating")
    updated = ensure_navigation(copy.deepcopy(tree))
    if updated == tree:
        raise RuntimeError("Existing entry must be reviewed")
    entry = next(i for g in updated for i in g.get("items",[]) if i["key"]==KEY)
    if entry["module"]!="vividdrama_library" or entry["href"]!="/vividdrama-library.html":
        raise RuntimeError("Incorrect partner entry")
    return (json.dumps(updated,indent=2,ensure_ascii=False)+"\n").encode()


def main(action):
    if action not in ("apply","rollback"):
        raise ValueError("Use apply or rollback")
    if release.run("findmnt","-n","-o","UUID","/mnt/data-disk")!="3e8ac4e8-7770-456d-9e89-2ec5dd405fa8":
        raise RuntimeError("Data disk unavailable")
    if action=="apply":
        BACKUP.mkdir(mode=0o700)
    changes=[]
    for name,path in TARGETS.items():
        if path.is_symlink():
            raise RuntimeError("Unexpected symlink")
        before=BACKUP/(name+".json")
        if action=="apply":
            before.write_bytes(path.read_bytes())
        old=before.read_bytes()
        new=update(old)
        if action=="rollback":
            old,new=new,old
            if path.read_bytes()==new:
                continue
        if path.read_bytes()!=old:
            raise RuntimeError("A newer navigation configuration exists, merge manually")
        changes.append((path,old,new))
    for path,old,new in changes:
        if path.read_bytes()!=old:
            raise RuntimeError("Concurrent navigation change")
        release.atomic(path,new,path)
        if path.read_bytes()!=new:
            raise RuntimeError("Navigation verification failed")
        print(path,release.sha(path),action)


if __name__=="__main__":
    main(sys.argv[1])
