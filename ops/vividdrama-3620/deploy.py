"""Apply only the library, its shared navigation change and the API hook."""
import fcntl
import importlib.util
import json
import os
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
spec = importlib.util.spec_from_file_location("release", REPO / "ops/youtube-channel-pool-20261214/deploy.py")
release = importlib.util.module_from_spec(spec)
spec.loader.exec_module(release)
release.HERE = HERE
release.NEW = ["features/vividdrama_library.py", "static/vividdrama-library.css",
               "static/vividdrama-transfer.js", "static/vividdrama-library.js", "static/vividdrama-library.html"]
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
    finally:
        os.close(fd)
