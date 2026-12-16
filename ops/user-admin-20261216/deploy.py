"""Scoped user-directory rollout using the existing drain, snapshot and rollback installer."""
import fcntl
import importlib.util
import json
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
spec = importlib.util.spec_from_file_location("installer", REPO / "ops/youtube-channel-pool-20261214/deploy.py")
installer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(installer)
installer.HERE = HERE
installer.NEW = ["features/admin_access.py", "static/admin-users.css", "static/admin-users.js"]
DRAIN = "/opt/x-upload-continuity/current/scripts/pipeline_service_drain.py"


def check():
    run = installer.run
    for hook, mode in [("ExecStop","stop"), ("ExecStartPost","start")]:
        if DRAIN + " " + mode not in run("systemctl","show",installer.API,"-p",hook,"--value"):
            raise RuntimeError("Missing API upload barrier")
    if run("systemctl","show",installer.API,"-p","TimeoutStopUSec","--value") != "infinity":
        raise RuntimeError("Service cannot wait for running uploads")
    status = json.loads(run("python3","-B",DRAIN,"status","--unit="+installer.API))
    if status["held"] and sys.argv[1] != "rollback":
        raise RuntimeError("Another release is draining this API")
    if sys.argv[1] != "rollback":
        run("node","--check",REPO/"static/admin-users.js")
        for source in ["app.py", "features/admin_access.py"]:
            compile((REPO/source).read_bytes(), source, "exec")
        retired = (installer.MAIN/"features/retired_modules.py").read_text()
        if "RETIRED_MODULES =" not in retired:
            raise RuntimeError("Check deployed retired permission keys")
    print("Pending claims covered by systemd drain:", len(status["pending"]), flush=True)


if __name__ == "__main__":
    guard = os.open(REPO.parent, os.O_RDONLY)
    try:
        fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        check()
        installer.main(restart_worker=False)
    finally:
        os.close(guard)
