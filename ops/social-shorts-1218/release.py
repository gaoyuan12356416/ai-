"""Scoped overlay on the installed CPU and HK report readers. No business data writes."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

SOURCE = Path(__file__).resolve().parents[2]
BASE = SOURCE.parent
APP = Path("/root/drama_material_service")
CPU = Path("/mnt/data-disk/gpu-backend-offload-20261123/social96/current")
HK = Path("/data/ai-backend-offload/read-current")
WEB = Path("/usr/share/nginx/html")
MODULE = Path("features/social_analytics")
READER = BASE / "reader"
BACKUP = BASE / "before"
SCHEDULERS = "/opt/publish-scheduler-health/current/scripts/publish_scheduler_health.py"
FILES = {
    "report.py": "8130063705238b46b61b9a095db5df2f9f64a2e3",
    "routes.py": "05edef6fa07d378774cdaa9c278e8924c06205cf",
    "warehouse_reader.py": "8824a85ddda483f03d32d7effe36407a7fc0afe7",
}
FALLBACK = dict(FILES, **{
    "report.py": "c8586b55fd975fb9df6a243180677fecaca3ec35",
    "warehouse_reader.py": "36c234a26850735bed0c31b2f12b3f27713fd58d",
    "read_index.py": None, "prepared_views.py": None,
})
ASSETS = {"social-analytics.js": "cf5382a1a3f21cd382afffc57b934ae953f0d64c",
          "social-analytics.html": "4a40f243d3312416f8138f29a499a7d9c571b8a4"}


def run(*args, **kwargs):
    subprocess.run(list(map(str, args)), check=True, **kwargs)


def blob(path):
    return subprocess.check_output(["git", "hash-object", str(path)], text=True).strip() if path.exists() else None


def copy(src, dst):
    tmp = dst.with_name(dst.name + ".shorts." + str(os.getpid()))
    shutil.copy2(src, tmp)
    os.replace(tmp, dst)


def change_files(root, names, source, backup, rollback=False, check=False):
    for name, original in names.items():
        expected = blob(source / name) if rollback else original
        if blob(root / name) != expected:
            raise RuntimeError("Changed since inspection: " + str(root / name))
        if rollback and blob(backup / name) != original:
            raise RuntimeError("Backup mismatch: " + name)
    if check:
        return
    if not rollback:
        backup.mkdir(parents=True)
        for name, original in names.items():
            if original:
                shutil.copy2(root / name, backup / name)
    for name, original in names.items():
        if rollback and original is None:
            (root / name).unlink()
        else:
            copy((backup if rollback else source) / name, root / name)


def prepare(link):
    old = link.resolve(strict=True)
    BACKUP.mkdir()
    (BACKUP / "previous").write_text(str(old))
    shutil.copytree(old, READER, symlinks=True, ignore=shutil.ignore_patterns("__pycache__"))
    expected = dict(FILES)
    if link == HK:
        # The previous HK build omitted the optional template-history lookup.
        expected["routes.py"] = "5b18f08112e742caeec5bd93958cad5c84bf8cd4"
    for name, digest in expected.items():
        if blob(old / MODULE / name) != digest:
            raise RuntimeError("Unexpected reader version: " + name)
        copy(SOURCE / MODULE / name, READER / MODULE / name)
    if link == CPU:
        change_files(APP / MODULE, FALLBACK, SOURCE / MODULE, BACKUP / "api", check=True)
        # Mirror the installed helper that changed with the public link migration.
        helper = Path("features/youtube_analytics/report.py")
        if blob(APP / helper) != "39de2ff07e4b7301a76774189879453ae4842a68":
            raise RuntimeError("YouTube source changed")
        copy(APP / helper, READER / helper)
        copy(APP / "features/public_link_ids.py", READER / "features/public_link_ids.py")
        for name in ("prepared_views.py", "read_index.py"):
            if blob(READER / MODULE / name) != blob(SOURCE / MODULE / name):
                raise RuntimeError("Index version changed")
    run(sys.executable, "-B", "-c", "from features.gpu_offload.reports import render; "
        "from features.social_analytics.prepared_views import engine_id; print(engine_id())", cwd=READER)


def refresh_stats():
    path = READER / "runtime.json"
    runtime = json.loads(path.read_text())
    paths = set(map(Path, runtime["primary_file_stats"]))
    paths.update((APP / MODULE / name).resolve() for name in FALLBACK)
    stats = {}
    for primary in paths:
        relative = primary.relative_to(APP.resolve())
        if (READER / relative).read_bytes() != primary.read_bytes():
            raise RuntimeError("Unrelated primary code changed: " + str(relative))
        s = primary.stat()
        stats[str(primary)] = [s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns]
    runtime.update(primary_file_stats=stats, compute_revision=BASE.name)
    path.write_text(json.dumps(runtime))


def switch(link, rollback=False, check=False):
    old = Path((BACKUP / "previous").read_text())
    if link.resolve() != (READER if rollback else old):
        raise RuntimeError("Reader pointer advanced")
    for name in FILES:
        if blob(READER / MODULE / name) != blob(SOURCE / MODULE / name):
            raise RuntimeError("Reader changed: " + name)
    service = "ai-backend-offload-reader" if link == HK else "ai-backend-social96-compute"
    if link == CPU:
        action = "rollback" if rollback else "deploy"
        baseline = BASE / (action + "-schedulers-before.json")
        if not check:
            run(sys.executable, SCHEDULERS, "snapshot", "--lane", "youtube", "--output", baseline)
        change_files(APP / MODULE, FALLBACK, SOURCE / MODULE, BACKUP / "api", rollback, check)
        if not rollback and not check:
            refresh_stats()
    if check:
        print("rollback verified", link)
        return
    tmp = link.with_name("shorts-" + str(os.getpid()))
    tmp.symlink_to(old if rollback else READER)
    os.replace(tmp, link)
    run("systemctl", "restart", service)
    run("systemctl", "is-active", service)
    if link == CPU:
        # Existing systemd ExecStop keeps the API alive until affected claims finish.
        try:
            run("systemctl", "restart", "drama-material-api.service")
        finally:
            run(sys.executable, SCHEDULERS, "restore", "--baseline", baseline, "--wait-seconds", 25,
                "--output", BASE / (action + "-schedulers-after.json"))
        run("systemctl", "is-active", "drama-material-api", service)


def web(rollback=False, check=False):
    targets = [(APP / "static", BACKUP / "static"), (WEB, BACKUP / "nginx")]
    for root, backup in targets:
        change_files(root, ASSETS, SOURCE / "static", backup, rollback, True)
    if not check:
        for root, backup in targets:
            change_files(root, ASSETS, SOURCE / "static", backup, rollback)


if __name__ == "__main__":
    scope, action = sys.argv[1:]
    link = {"cpu": CPU, "hk": HK, "web": None}[scope]
    if action == "prepare" and link:
        prepare(link)
    elif action in ("apply", "rollback", "check-rollback"):
        flags = dict(rollback=action != "apply", check=action == "check-rollback")
        switch(link, **flags) if link else web(**flags)
    else:
        raise SystemExit("Use cpu|hk|web and prepare|apply|check-rollback|rollback")
