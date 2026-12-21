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
    "report.py": "3d7bd3570c06f945e44933fa51d8f40430097852",
    "warehouse_reader.py": "0e36f97986a0b67d32c70337328be6af1ec2c206",
}
release.FALLBACK = release.FILES.copy()
release.ASSETS = {
    "social-analytics.js": "d7f6cf21897431a317731eb8116b342060299322",
    "social-analytics.html": "995de0acb5a434ad29ee7bdfa81360fc0f25df2e",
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
