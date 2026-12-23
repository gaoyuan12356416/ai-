"""Apply only the X preflight diff to the CPU or GPU working set."""
import hashlib
import importlib
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import unittest

STAGE = Path(__file__).resolve().parents[3]
LIVE = Path.cwd().resolve()
FILES = ("features/x_posts/media_repair.py", "features/pipeline_dispatch/executors.py")
TEST = STAGE / "source/scripts/test_x_standard_upload_budget.py"
PREIMAGES = {
    "cpu": ("b1f40b840e46a3373da41efb45ce57f8bab1f526381f0871db54cae010576382",
            "f06be3475659c37f39001c7ed6833346eb3ff9856efc4ad54ae2258fb10d3cc5",
            "1f88b59a2d59bf31c83967a1ba7812e576a2ba284c1937efe18fa919c3ed509a"),
    "gpu": ("5fbcde9f179e9a12ebed903a78389d412682ea11d600fdf9c7c3b8857d92e80d",
            "40e4d0a1e5f714b1bb3fa61a5bf80eacb643ea48de973bc54a139a7933308766",
            "f7deaf1a188984813ef328e645f5e39b3c8f8ebe036b387c9a6e48325212520c")
}
CANDIDATE = STAGE / "candidate"
BACKUP = STAGE / "backup"


def check(ok, message):
    if not ok:
        raise RuntimeError(message)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def hashes(root):
    return [digest(root / name) for name in FILES]


def save(name, obj):
    p = STAGE / name
    temp = p.with_suffix(".tmp")
    temp.write_text(json.dumps(obj, sort_keys=True))
    os.replace(temp, p)


def smoke(root):
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(LIVE))
    for name in FILES:
        package = importlib.import_module(".".join(Path(name).parts[:2]))
        package.__path__.insert(0, str((root/name).parent))
    sys.path.insert(0, str(TEST.parent))
    tests = unittest.defaultTestLoader.loadTestsFromName(TEST.stem)
    result = unittest.TextTestRunner(verbosity=0).run(tests)
    check(result.wasSuccessful() and result.testsRun >= 5, "budget tests failed")
    for name in FILES:
        mod = importlib.import_module(".".join(Path(name).with_suffix("").parts))
        check(Path(mod.__file__).resolve() == root/name, "unexpected test import")
    return result.testsRun


def child(pid, parent):
    try:
        info = dict(line.split(":",1) for line in Path("/proc",str(pid),"status").read_text().splitlines() if ":" in line)
        return (int(info["PPid"]) == parent and "Z" not in info["State"]
                and int(info["SigCgt"],16) & (1 << (signal.SIGTERM - 1))
                and Path("/proc",str(pid),"cwd").resolve() == LIVE)
    except (FileNotFoundError, ProcessLookupError):
        return False


def install_file(src, dest):
    with tempfile.NamedTemporaryFile(dir=dest.parent,delete=False) as f:
        f.write(src.read_bytes())
        os.fsync(f.fileno())
        st = dest.stat()
        os.fchown(f.fileno(),st.st_uid,st.st_gid)
        os.fchmod(f.fileno(),st.st_mode & 0o777)
    os.replace(f.name,dest)


def run(node, action, commit, parent, pids):
    variant = "cpu" if node=="cpu-main" else "gpu"
    before = list(PREIMAGES[variant][:2])
    check(parent > 1 and Path("/proc",str(parent),"cwd").resolve()==LIVE, "parent changed")
    check(digest(LIVE/"features/pipeline_dispatch/worker.py")==PREIMAGES[variant][2],"review worker drain")
    check((STAGE/"commit").read_text().strip()==commit,"unexpected source")
    check(all(not (LIVE/n).is_symlink() for n in FILES),"unexpected symlink")
    if action=="stage":
        check(hashes(LIVE)==before and not BACKUP.exists(),"production drift")
        for name in FILES:
            (CANDIDATE/name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(LIVE/name,CANDIDATE/name)
        subprocess.run(["git","apply","--whitespace=error-all",str(STAGE/"changes.patch")],cwd=CANDIDATE,check=True)
        state = dict(node=node,commit=commit,live=str(LIVE),parent=parent,before=before,
                     after=hashes(CANDIDATE),tests=smoke(CANDIDATE))
        save("stage.json",state)
        return state
    state=json.loads((STAGE/"stage.json").read_text())
    check((state["node"],state["commit"],state["live"])==(node,commit,str(LIVE)), "wrong target")
    check(hashes(CANDIDATE)==state["after"], "staging changed")
    if action in ("install","rollback"):
        install = action=="install"
        previous, target = (before,state["after"]) if install else (state["after"],before)
        check(hashes(LIVE)==previous,"live code changed")
        if install:
            check(parent==state["parent"],"supervisor changed")
            for name in FILES:
                (BACKUP/name).parent.mkdir(parents=True,exist_ok=True)
                if not (BACKUP/name).exists():
                    shutil.copy2(LIVE/name,BACKUP/name)
        check(hashes(BACKUP)==before,"invalid backup")
        old = [pid for pid in pids if child(pid,parent)]
        record=dict(action=action,parent=parent,old=old,expected=target,commit=commit,node=node)
        save("rotation.json",record)
        for name in (FILES if install else reversed(FILES)):
            check(digest(LIVE/name)==previous[FILES.index(name)],"concurrent change")
            install_file((CANDIDATE if install else BACKUP)/name, LIVE/name)
        check(hashes(LIVE)==target,"install mismatch")
        # Only preparation workers. Their handler drains the active claim and
        # its receipt; the supervisor replaces them via multiprocessing spawn.
        for pid in old:
            if child(pid,parent):
                try:
                    os.kill(pid,signal.SIGTERM)
                except ProcessLookupError:
                    pass
    record=json.loads((STAGE/"rotation.json").read_text())
    check(parent==record["parent"] and hashes(LIVE)==record["expected"] and hashes(BACKUP)==before,"rotation drift")
    record["remaining"]=[p for p in record["old"] if child(p,parent)]
    if action=="verify" and record["action"]=="install":
        record["tests"]=smoke(LIVE)
    save("latest.json",record)
    return record


if __name__=="__main__":
    print(json.dumps(run(sys.argv[1],sys.argv[2],sys.argv[3],int(sys.argv[4]),list(map(int,sys.argv[5:])))))
