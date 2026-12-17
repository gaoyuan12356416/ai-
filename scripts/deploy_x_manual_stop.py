"""Install or roll back just the manual stop endpoints and publishing page.

Run from a dedicated two-commit GitHub checkout at <release>/source. The
parent commit holds the exact production input for each affected file.
"""
import contextlib
import datetime
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

SRC = Path(__file__).resolve().parents[1]
ROOT = SRC.parent
OWNER = Path("/opt/x-post-automation/current")
MAIN = Path("/root/drama_material_service")
PUBLIC = Path("/usr/share/nginx/html")
HEALTH = "/opt/publish-scheduler-health/current/scripts/publish_scheduler_health.py"
GATEWAY = "features/x_video_publish/gateway.py"
BACKEND = [GATEWAY, "features/x_video_publish/core.py", "features/x_video_publish/service.py",
           "features/x_posts/service.py"]
STATIC = ["static/x-video-account-settings.js", "static/x-video-publish.js",
          "static/x-video-publish.css", "static/x-video-publish.html"]
TRIGGERS = ["x-post-manual", "x-post-schedule", "x-post-schedule-claim"]


def output(*cmd):
    return subprocess.check_output(cmd, cwd=SRC, text=True).strip()


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def require(condition, detail):
    if not condition:
        raise RuntimeError(str(detail))


def files():
    for name in BACKEND:
        yield "owner", name, OWNER / name
    yield "main", GATEWAY, MAIN / GATEWAY
    for name in STATIC:
        yield "main", name, MAIN / name
        yield "public", name, PUBLIC / Path(name).name


def stage():
    manifest = {"commit": output("git", "rev-parse", "HEAD"), "files": {}}
    for part, name, path in files():
        require(output("git", "hash-object", "--no-filters", path) == output("git", "rev-parse", "HEAD^:"+name),
                "Unexpected live change: " + str(path))
        source = SRC / name
        require(output("git", "hash-object", "--no-filters", source) == output("git", "rev-parse", "HEAD:"+name), name)
        if name.endswith(".py"):
            compile(source.read_bytes(), name, "exec")
        if name.endswith(".js"):
            subprocess.run(["node", "--check", source], check=True)
        manifest["files"][str(path)] = [str(path.resolve()), digest(path), digest(source)]
    for part, name, path in files():
        backup = ROOT / "backup" / part / name
        backup.parent.mkdir(parents=True, exist_ok=True)
        if not backup.exists():
            shutil.copy2(path, backup)
        require(digest(backup) == manifest["files"][str(path)][1], backup)
    (ROOT / "manifest.json").write_text(json.dumps(manifest, indent=2))
    print("Backed up", len(manifest["files"]), "files for", manifest["commit"], flush=True)


@contextlib.contextmanager
def scheduler(lane, audit):
    before = audit / ("schedulers-before.json" if lane == "x" else "youtube-before.json")
    after = audit / ("schedulers-after.json" if lane == "x" else "youtube-after.json")
    subprocess.run(["python3", HEALTH, "snapshot", "--lane", lane, "--output", before], check=True)
    try:
        if lane == "x":
            states = json.loads(before.read_text())["states"]
            timers = [u+".timer" for u in TRIGGERS if states[u+".timer"]["ActiveState"] == "active"]
            if timers:
                subprocess.run(["systemctl", "stop", *timers], check=True)
            while any(output("systemctl", "show", u+".service", "-p", "ActiveState", "--value")
                      not in ("inactive", "failed") for u in TRIGGERS):
                time.sleep(1)
        yield
    finally:
        with (audit / (lane+"-restore.log")).open("w") as log:
            subprocess.run(["python3", HEALTH, "restore", "--baseline", before, "--wait-seconds", "25",
                            "--output", after], stdout=log, check=True)


def switch(rollback):
    manifest = json.loads((ROOT / "manifest.json").read_text())
    require(manifest["commit"] == output("git", "rev-parse", "HEAD"), "checkout changed")
    audit = ROOT / (("rollback-" if rollback else "deploy-") + datetime.datetime.utcnow().strftime("%Y%m%dT%H%M%SZ"))
    audit.mkdir()
    changes = []
    for part, name, path in files():
        absolute, old, new = manifest["files"][str(path)]
        require(str(path.resolve()) == absolute, path)
        prior, target = (new, old) if rollback else (old, new)
        source = ROOT / "backup" / part / name if rollback else SRC / name
        require(digest(source) == target, source)
        if rollback and digest(path) == target:
            continue
        require(digest(path) == prior, "Live file changed: " + str(path))
        changes.append((part, name, path, source, prior, target))

    def install(items):
        for part, name, path, source, prior, target in items:
            require(str(path.resolve()) == manifest["files"][str(path)][0] and digest(path) == prior, path)
            temp = path.with_name("."+path.name+".x-stop-"+str(os.getpid()))
            shutil.copyfile(source, temp)
            shutil.copymode(path, temp)
            require(digest(temp) == target, temp)
            os.replace(temp, path)
            print("Installed", path, flush=True)

    static = [r for r in changes if r[1] in STATIC]
    if rollback:
        install(static)
    for lane, part, service in (("x", "owner", "x-post-automation.service"),
                                ("youtube", "main", "drama-material-api.service")):
        group = [r for r in changes if r[0] == part and r[1] in BACKEND]
        if not group:
            continue
        require("pipeline_service_drain.py" in output("systemctl", "show", service, "-p", "ExecStop")
                and output("systemctl", "show", service, "-p", "TimeoutStopUSec", "--value") == "infinity", service)
        with scheduler(lane, audit):
            install(group)
            with (audit / (lane+"-activation.log")).open("w") as log:
                command = (["systemctl", "restart", service] if lane == "x" else
                           ["bash", MAIN / "scripts/safe_restart_drama_api.sh"])
                subprocess.run(command, check=True, stdout=log, stderr=subprocess.STDOUT)
            require(output("systemctl", "is-active", service) == "active", service)
            require(not (Path("/run/pipeline-service-drain") / (service+".json")).exists(), service)
    if not rollback:
        install(static)
    for _, _, path in files():
        require(digest(path) == manifest["files"][str(path)][1 if rollback else 2], path)
    print("Verified", manifest["commit"], audit, flush=True)


if __name__ == "__main__":
    require(output("findmnt", "-n", "-o", "UUID", "/mnt/data-disk") == "3e8ac4e8-7770-456d-9e89-2ec5dd405fa8"
            and Path("/mnt/data-disk") in ROOT.parents, "data disk unavailable")
    action, = sys.argv[1:]
    if action == "stage":
        require(not (ROOT / "manifest.json").exists(), "already staged")
        stage()
    elif action in ("apply", "rollback"):
        switch(action == "rollback")
    else:
        raise SystemExit("stage | apply | rollback")
