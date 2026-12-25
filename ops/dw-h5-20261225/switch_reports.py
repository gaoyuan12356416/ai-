"""Atomically select a tested scheduler release. Never dispatch, replay or alter reports."""
import argparse
import os
from pathlib import Path
import subprocess

BASE = Path("/mnt/data-disk/dw-h5-20261225")
GROUP = Path("/mnt/data-disk/social-revenue-daily")
TARGETS = {
    "revenue": (GROUP, GROUP / "releases/2df3800e9edaabdaf4e69d09c971f722d4d1dadc", "social-revenue-daily"),
    "owner": (Path("/opt/youtube-publisher-daily-report"), BASE / "owner", "youtube-publisher-daily-report"),
}


def change(name, action):
    root, new, unit = TARGETS[name]
    old = Path((BASE / "backup" / (name + ".previous")).read_text().strip())
    before, after = (old, new) if action == "activate" else (new, old)
    current = root / "current"
    if not current.is_symlink() or not after.is_dir():
        raise RuntimeError("missing_release")
    if current.resolve() == after:
        print(name, "already selected", after)
        return
    if current.resolve() != before:
        raise RuntimeError("release_changed")
    state = subprocess.check_output(["systemctl", "show", unit + ".service",
                                     "--property=ActiveState", "--value"], text=True).strip()
    if state not in ("inactive", "failed"):
        raise RuntimeError("report_in_progress " + state)
    temp = root / (".h5-next-" + str(os.getpid()))
    temp.symlink_to(after)
    try:
        os.replace(temp, current)
    finally:
        if temp.is_symlink():
            temp.unlink()
    print(name, before, "->", current.resolve())


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("activate", "rollback"))
    parser.add_argument("target", choices=TARGETS)
    args = parser.parse_args()
    change(args.target, args.action)
