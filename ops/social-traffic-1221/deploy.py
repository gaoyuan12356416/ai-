"""Install only the report reader modules and matching static files."""
import importlib.util
import os
from pathlib import Path
import shutil
import sys

# Reuse the checked, atomic per-file switch and scheduler-aware reader switch.
spec = importlib.util.spec_from_file_location("release", Path(__file__).parents[1] / "social-shorts-1218/release.py")
release = importlib.util.module_from_spec(spec)
spec.loader.exec_module(release)
release.FILES = {
    "report.py": "b8de8d256c3b41b322845921a5a62ce8b2ae56cc",
    "warehouse_reader.py": "a795aecf9403f60dfbe37d31277a18102a3011a1",
}
release.FALLBACK = release.FILES.copy()
release.ASSETS = {
    "social-analytics.js": "31ef8b2d137fcf2d1e6d49d54ce8ce52e5195772",
    "social-analytics.html": "9dc575e36e973b279830331d4b8a00527d64a9a0",
}

original_change = release.change_files


def change(root, names, source, backup, rollback=False, check=False):
    # The optimized process verifies primary_file_stats (including inode).
    # Save the old API inodes so switching back restores a compatible reader.
    if root != release.APP / release.MODULE:
        return original_change(root, names, source, backup, rollback, check)
    original_change(root, names, source, backup, rollback, True)
    if check:
        return
    if not rollback:
        backup.mkdir(parents=True)
        for name in names:
            os.link(root / name, backup / name)
        for name in names:
            release.copy(source / name, root / name)
    else:
        for name in names:
            temp = root / (name + ".restore." + str(os.getpid()))
            os.link(backup / name, temp)
            os.replace(temp, root / name)


def prepare(link):
    old = link.resolve(strict=True)
    for name, digest in release.FILES.items():
        if release.blob(old / release.MODULE / name) != digest:
            raise RuntimeError("Reader baseline changed: " + name)
    if link == release.CPU:
        change(release.APP / release.MODULE, release.FALLBACK, release.SOURCE / release.MODULE,
               release.BACKUP / "api", check=True)
        release.web(check=True)
    release.BACKUP.mkdir()
    (release.BACKUP / "previous").write_text(str(old))
    shutil.copytree(old, release.READER, symlinks=True, ignore=shutil.ignore_patterns("__pycache__"))
    for name in release.FILES:
        release.copy(release.SOURCE / release.MODULE / name, release.READER / release.MODULE / name)
    release.run(sys.executable, "-B", "-c", "from features.gpu_offload.reports import render; "
                "from features.social_analytics.prepared_views import engine_id; print(engine_id())",
                cwd=release.READER)


if __name__ == "__main__":
    release.change_files = change
    scope, action = sys.argv[1:]
    link = {"cpu": release.CPU, "hk": release.HK, "web": None}[scope]
    if action == "prepare" and link:
        prepare(link)
    elif action in ("apply", "rollback", "check-rollback"):
        flags = dict(rollback=action != "apply", check=action == "check-rollback")
        if link:
            release.switch(link, **flags)
        else:
            release.web(**flags)
    else:
        raise SystemExit("Expected cpu|hk|web prepare|apply|check-rollback|rollback")
