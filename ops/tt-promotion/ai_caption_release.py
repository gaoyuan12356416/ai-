"""Switch the TT caption oneshot and its editor assets on the existing composite runtime."""

import argparse
import fcntl
import json
from pathlib import Path
import shutil
import subprocess
import tempfile

import deploy


BASE = "dd93f5d3cf95e742d9a0e8f6c3f7a2ee59312fe8"
ROOT = Path("/mnt/data-disk/tt-ai-caption-20261203")
ASSETS = ("static/tt-promotion-auto.js", "static/tt-promotion-auto.html")
FILES = ("features/tt_promotion/pub_copy.py", *ASSETS)


def committed(rev, rel):
    return subprocess.check_output(["git", "-C", str(deploy.SRC), "show", rev + ":" + rel])


def stage(folder, commit):
    previous = deploy.CURRENT.resolve(strict=True)
    if (folder / "manifest.json").is_file():
        return
    with tempfile.TemporaryDirectory(prefix=".stage-", dir=ROOT) as tmp:
        bundle = Path(tmp) / "release"
        bundle.mkdir()
        (bundle / "before").mkdir(mode=0o700)
        (bundle / "stage").mkdir(mode=0o700)
        runtime = bundle / "runtime"
        shutil.copytree(previous, runtime, symlinks=True, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        records, hashes = [], {}
        for rel in FILES:
            before, after = committed(BASE, rel), committed(commit, rel)
            if (previous / rel).read_bytes() != before or not (runtime / rel).resolve().is_relative_to(runtime):
                raise RuntimeError("inspect concurrent TT runtime change: " + rel)
            deploy.atomic(runtime / rel, after)
            hashes[rel] = deploy.sha(after)
            if rel in ASSETS:
                for target in (deploy.MAIN / rel, deploy.PUBLIC / Path(rel).name):
                    if target.read_bytes() != before:
                        raise RuntimeError("inspect concurrent TT editor change: " + str(target))
                    index = len(records)
                    deploy.atomic(bundle / "before" / str(index), before)
                    deploy.atomic(bundle / "stage" / str(index), after)
                    records.append(dict(index=index, target=str(target), before=deploy.sha(before), after=deploy.sha(after)))
        link = dict(link=str(deploy.CURRENT), before=str(previous), after=str(folder / "runtime"))
        deploy.write_manifest(bundle, dict(commit=commit, base=BASE, link=link, hashes=hashes, files=records))
        bundle.rename(folder)


def switch(folder, rollback):
    record = json.loads((folder / "manifest.json").read_text())
    link = record["link"]
    if str(deploy.CURRENT.resolve()) not in (link["before"], link["after"]):
        raise RuntimeError("another TT runtime is active")
    target_runtime = Path(link["before" if rollback else "after"])
    for rel, expected in record["hashes"].items():
        wanted = deploy.sha(committed(record["base"], rel)) if rollback else expected
        if deploy.blob(target_runtime / rel) != wanted:
            raise RuntimeError("TT switch target changed: " + rel)
    for entry in record["files"]:
        if deploy.blob(Path(entry["target"])) not in (entry["before"], entry["after"]):
            raise RuntimeError("later editor asset preserved: " + entry["target"])
    # The timer starts a new interpreter in CURRENT every tick. Existing jobs finish in their old cwd.
    deploy.switch_link(link, rollback)
    for entry in record["files"]:
        deploy.file_switch(entry, folder, rollback)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("stage", "activate", "rollback"))
    action = parser.parse_args().action
    commit = subprocess.check_output(["git", "-C", str(deploy.SRC), "rev-parse", "HEAD"], text=True).strip()
    uuid = subprocess.check_output(["findmnt", "-n", "-o", "UUID", "--target", "/mnt/data-disk"], text=True).strip()
    if uuid != "3e8ac4e8-7770-456d-9e89-2ec5dd405fa8" or not Path("/mnt/data-disk").is_mount():
        raise RuntimeError("mounted data disk required")
    ROOT.mkdir(exist_ok=True)
    release = ROOT / commit
    with (deploy.DEPLOY / "promotion-update.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if action == "stage":
            stage(release, commit)
        else:
            switch(release, action == "rollback")
    print(action, commit, release)
