#!/usr/bin/env python3
"""Switch only the library API and UI. The running importer already consumes frozen item rows."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess

if __package__:
    from . import upgrade as up
else:
    import upgrade as up

base = up.base
BASE_COMMIT = "b0b2b58fbd96928cd5cd164b1e269c087e6af15c"
FILES = [f"{base.PACKAGE.as_posix()}/{name}.py" for name in
         ("material_jobs", "material_picker", "material_provider", "service")] + [
             "static/" + name for name in base.BASE]


def stage(record, source, commit, old):
    previous = up.manifest(old)
    base.check(previous["commit"] == BASE_COMMIT and not (old / base.PACKAGE / "material_picker.py").exists(),
               "Unexpected library release")
    up.verify(old)
    base.check(not record.exists() and old not in record.parents, "Use a new record directory")
    record.mkdir(parents=True, mode=0o700)
    for script in (__file__, up.__file__, base.__file__):
        shutil.copy2(script, record / Path(script).name)
    release = record / "release"
    shutil.copytree(old, release, symlinks=True, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    hashes = {rel: base.sha(source / rel) for rel in FILES}
    for rel, digest in hashes.items():
        dest = release / rel
        base.check(release in dest.parent.resolve().parents, "Unsafe release path")
        base.install(source / rel, dest, digest)
    for i, site in enumerate(base.SITES):
        backup = record / "backup" / str(i)
        backup.mkdir(parents=True)
        for name in base.BASE:
            base.install(site / name, backup / name, previous["files"]["static/" + name])
    saved = dict(previous=str(old), previous_commit=previous["commit"], source=str(source),
                 commit=commit, files={**previous["files"], **hashes})
    (record / "manifest.json").write_text(json.dumps(saved, indent=2) + "\n")
    print(f"Rollback: python3 {record}/picker_release.py rollback --record {record}", flush=True)
    return release


def transition(record, current, target, rollback=False):
    previous, desired = up.manifest(current)["files"], up.manifest(target)["files"]
    up.verify(current, desired if rollback else None)
    up.verify(target, previous)
    subprocess.run(["/usr/bin/python3", "-B", "-c",
                    "from features.moboreels_library import service, material_worker"],
                   cwd=target, check=True, timeout=30)
    # Only the API produces tasks. A picked run is born running with its complete
    # set of item rows, so the pre-picker worker never expands it to a full list.
    base.idle()
    try:
        up.handoff(base.LIB, current, rollback)
        up.snapshot(record, rollback)
        up.link(current, target)
    except BaseException:
        if base.CURRENT.resolve() == current and base.state(base.LIB) == "inactive":
            up.start(base.LIB, current)
        raise
    up.start(base.LIB, target)
    for name in base.BASE:  # CSS and JS before HTML
        rel = "static/" + name
        for i, site in enumerate(base.SITES):
            dest = site / name
            digest = base.sha(dest)
            if digest == desired[rel]:
                continue
            base.check(digest == previous[rel], f"Unexpected static change: {dest}")
            src = record / "backup" / str(i) / name if rollback else target / rel
            base.install(src, dest, desired[rel])
    up.verify(target)
    print("Active:", target, up.manifest(target)["commit"], flush=True)


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("deploy", "rollback"))
    parser.add_argument("--record", type=Path, required=True)
    parser.add_argument("--source", type=Path)
    parser.add_argument("--commit")
    args = parser.parse_args()
    record, current = args.record.resolve(), base.CURRENT.resolve(strict=True)
    base.check(base.DISK in record.parents and os.access(base.DISK, os.W_OK)
               and base.run("findmnt", "-n", "-o", "UUID", base.DISK) == "3e8ac4e8-7770-456d-9e89-2ec5dd405fa8",
               "Record path must be on the mounted data disk")
    if args.action == "deploy":
        if not args.source or not args.commit:
            parser.error("deploy requires --source and --commit")
        target = stage(record, args.source.resolve(strict=True), args.commit, current)
        try:
            transition(record, current, target)
        except Exception:
            if base.CURRENT.resolve() == target:
                transition(record, target, current, rollback=True)
            raise
    else:
        base.check(current == record / "release", "A different release is active")
        target = Path(up.manifest(current)["previous"])
        base.check(up.manifest(target)["commit"] == BASE_COMMIT, "Unexpected rollback target")
        transition(record, current, target, rollback=True)


if __name__ == "__main__":
    main()
