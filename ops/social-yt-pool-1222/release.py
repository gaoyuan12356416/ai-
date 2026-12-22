"""Overlay the collector and static page only. Readers already use frozen template labels."""
import importlib.util
import os
from pathlib import Path
import shutil
import sys

spec = importlib.util.spec_from_file_location("release", Path(__file__).parents[1] / "social-shorts-1218/release.py")
release = importlib.util.module_from_spec(spec)
spec.loader.exec_module(release)
release.ASSETS = {
    "social-analytics.js": "fd265eb951262299caad5d70c795afb286642dfa",
    "social-analytics.html": "55760c713ef9064174346a1d66303393347b5fed",
}
FILES = {
    "adapters.py": "2cd75ab3f2210307d6797d0b8e20988f854aa73a",
    "publish_templates.py": "b09af81a636a4d5f9562f366c359f121425b7aca",
}
LINK = Path("/opt/social-analytics-warehouse/current")
CANDIDATE = release.BASE / "warehouse"
PREVIOUS = release.BACKUP / "previous"


def verify(old):
    for name, expected in FILES.items():
        if release.blob(old / release.MODULE / name) != expected:
            raise RuntimeError("Collector baseline changed: " + name)
        source = release.SOURCE / release.MODULE / name
        if not source.is_file() or release.blob(CANDIDATE / release.MODULE / name) != release.blob(source):
            raise RuntimeError("Collector candidate mismatch: " + name)


def prepare():
    old = LINK.resolve(strict=True)
    release.web(check=True)
    release.BACKUP.mkdir()
    PREVIOUS.write_text(str(old))
    shutil.copytree(old, CANDIDATE, symlinks=True, ignore=shutil.ignore_patterns("__pycache__"))
    for name in FILES:
        release.copy(release.SOURCE / release.MODULE / name, CANDIDATE / release.MODULE / name)
    verify(old)
    release.run(sys.executable, "-B", "-c",
                "from features.social_analytics import warehouse_refresh, adapters, publish_templates",
                cwd=CANDIDATE)


def switch(rollback=False, check=False):
    old = Path(PREVIOUS.read_text())
    if LINK.resolve(strict=True) != (CANDIDATE if rollback else old):
        raise RuntimeError("Collector pointer advanced")
    verify(old)
    release.web(rollback=rollback, check=check)
    if not check:
        tmp = LINK.with_name("yt-pool-" + str(os.getpid()))
        tmp.symlink_to(old if rollback else CANDIDATE)
        os.replace(tmp, LINK)
    print("checked" if check else "installed", LINK.resolve())


if __name__ == "__main__":
    action, = sys.argv[1:]
    if action == "prepare":
        prepare()
    elif action in ("apply", "rollback", "check-rollback"):
        switch(rollback=action != "apply", check=action == "check-rollback")
    else:
        raise SystemExit("Use prepare | apply | check-rollback | rollback")
