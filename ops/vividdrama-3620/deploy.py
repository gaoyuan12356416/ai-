"""Upgrade the existing library and its two saved menu entries in place."""
import fcntl
import importlib.util
import json
import os
from pathlib import Path
import sys

import menu

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
spec = importlib.util.spec_from_file_location("release", REPO / "ops/youtube-channel-pool-20261214/deploy.py")
release = importlib.util.module_from_spec(spec)
spec.loader.exec_module(release)
release.HERE = HERE
release.NEW = []  # All files already exist and have a recorded baseline.
DRAIN = "/opt/x-upload-continuity/current/scripts/pipeline_service_drain.py"


def check():
    for hook, mode in (("ExecStop","stop"), ("ExecStartPost","start")):
        if DRAIN + " " + mode not in release.run("systemctl","show",release.API,"-p",hook,"--value"):
            raise RuntimeError("API must use the installed upload barrier")
    if release.run("systemctl","show",release.API,"-p","TimeoutStopUSec","--value") != "infinity":
        raise RuntimeError("Check systemd drain timeout")
    status = json.loads(release.run("python3","-B",DRAIN,"status","--unit="+release.API))
    if status["held"] and sys.argv[1] != "rollback":
        raise RuntimeError("API switch already in progress")
    print("Pending claims protected by systemd drain:", len(status["pending"]), flush=True)
    if sys.argv[1] != "rollback":
        for path in menu.TARGETS.values():
            menu.update(path.read_bytes())
        for source in ("app.py", "features/vividdrama_library.py"):
            compile((REPO/source).read_bytes(), source, "exec")
        for source in ("quick-nav.js", "vividdrama-library.js", "vividdrama-transfer.js"):
            release.run("node","--check",REPO/"static"/source)


if __name__ == "__main__":
    fd = os.open(release.MAIN, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        check()
        release.main(restart_worker=False)
        if sys.argv[1] == "apply" or (sys.argv[1] == "rollback" and menu.BACKUP.exists()):
            menu.main(sys.argv[1])
    finally:
        os.close(fd)
