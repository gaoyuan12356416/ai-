"""Install the isolated TT promotion changes from a GitHub checkout. Roll back code only."""

import argparse
from contextlib import closing
import fcntl
import hashlib
import json
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import tempfile

import deploy
from channel_membership_release import HEALTH, wait_health
from update import git_contents


BASE = "b1f532aa30adf0fafd59cd3c2cf8ab32f41ea442"
ROOT = Path("/mnt/data-disk/tt-receipts-copy-20261203")
MODULES = "features/tt_promotion"
SHARED = ("features/story_copy", "twitter_text", "regex")
API = "tt-promotion.service"
TIMERS = ("tt-promotion-run.timer", "tt-promotion-copy.timer", "tt-promotion-profile.timer")
LEGACY_DB = Path("/mnt/data-disk/tt-auto-post-publisher/tt-auto-post.sqlite3")


def git(*args):
    return subprocess.check_output(["git", "-C", str(deploy.SRC), *args], text=True).strip()


def digest_tree(path):
    total = hashlib.sha256()
    for p in sorted(path.rglob("*")):
        if p.is_file() and "__pycache__" not in p.parts and p.suffix != ".pyc":
            total.update(p.relative_to(path).as_posix().encode() + b"\0" + p.read_bytes() + b"\0")
    return total.hexdigest()


def ledger_backup(source, dest):
    if dest.is_file():
        return
    if shutil.disk_usage(dest.parent).free <= source.stat().st_size:
        raise RuntimeError("insufficient space for the SQLite snapshot: " + str(source))
    with tempfile.NamedTemporaryFile(dir=dest.parent, prefix=".snapshot-", delete=False) as temp:
        work = Path(temp.name)
    try:
        with closing(sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)) as reader:
            with closing(sqlite3.connect(work)) as writer:
                reader.backup(writer, pages=1024, sleep=0.1)
                if writer.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                    raise RuntimeError("SQLite snapshot integrity failed: " + str(source))
        work.replace(dest)
    finally:
        work.unlink(missing_ok=True)


def source_paths(base, commit):
    return git("diff", "--no-renames", "--name-only", base, commit, "--", MODULES, "static/tt-promotion*").splitlines()


def patch_files(bundle, previous, revision, commit):
    hashes, files = {}, []
    runtime = bundle / "runtime"
    for rel in source_paths(revision, commit):
        base, new = git_contents(revision, rel), git_contents(commit, rel)
        before = deploy.sha(base) if base is not None else None
        after = deploy.sha(new) if new is not None else None
        asset = rel.startswith("static/")
        old = deploy.blob(previous / rel)
        if old != before and not (asset and old is None):
            raise RuntimeError("current runtime differs from Git base: " + rel)
        target = runtime / rel
        if not target.resolve().is_relative_to(runtime):
            raise RuntimeError("changed module belongs to a different live release: " + rel)
        if new is None:
            target.unlink(missing_ok=True)
        else:
            deploy.atomic(target, new)
        hashes[rel] = {"before": old, "after": after}
        if asset:
            for dst in (deploy.MAIN / rel, deploy.PUBLIC / Path(rel).name):
                if deploy.blob(dst) != before:
                    raise RuntimeError("current static file differs from Git base: " + str(dst))
                idx = len(files)
                if base is not None:
                    deploy.atomic(bundle / "before" / str(idx), base)
                if new is not None:
                    deploy.atomic(bundle / "stage" / str(idx), new)
                files.append(dict(target=str(dst), index=idx, before=before, after=after))
    return hashes, files


def pin_generator(runtime):
    release = deploy.STORY.resolve(strict=True)
    pins = {}
    for rel in SHARED:
        source = (release / rel).resolve(strict=True)
        slot = runtime / rel
        if slot.is_symlink():
            slot.unlink()
        elif slot.exists():
            raise RuntimeError("inspect existing TT provider dependency: " + rel)
        slot.symlink_to(source, target_is_directory=True)
        pins[rel] = dict(target=str(source), digest=digest_tree(source))
    provenance = release.parent / "release.json"
    revision = None
    if provenance.is_file():
        entry = json.loads(provenance.read_text()).get("copy", {})
        if isinstance(entry, dict) and entry.get("release") == str(release):
            revision = entry.get("revision")
    return dict(release=str(release), revision=revision, packages=pins)


def check_imports(runtime, paths):
    modules = [rel[:-3].replace("/", ".") for rel, h in paths.items()
               if rel.startswith(MODULES + "/") and rel.endswith(".py") and h["after"]]
    code = "\n".join((
        "import importlib,inspect,sys",
        "from features.story_copy import alerts,generator,model,store",
        "assert 'model' in inspect.signature(generator.run_request).parameters",
        "assert generator.CAPACITY_FALLBACK_MODEL",
        "for name in sys.argv[1:]: importlib.import_module(name)",
    ))
    deploy.run("runuser", "-u", "tt-post", "--", "/usr/bin/python3", "-B", "-c", code, *modules, cwd=runtime)


def stage(folder, commit):
    if not (folder / "manifest.json").is_file():
        previous = deploy.CURRENT.resolve(strict=True)
        base = previous.parent.name if re.fullmatch(r"[0-9a-f]{40}", previous.parent.name) else BASE
        git("merge-base", "--is-ancestor", base, commit)
        with tempfile.TemporaryDirectory(prefix=".stage-", dir=ROOT) as scratch:
            bundle = Path(scratch) / "release"
            bundle.mkdir(mode=0o755)
            for name in ("before", "stage"):
                (bundle / name).mkdir(mode=0o700)
            runtime = bundle / "runtime"
            shutil.copytree(previous, runtime, symlinks=True, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
            hashes, files = patch_files(bundle, previous, base, commit)
            pins = pin_generator(runtime)
            ledger_backup(deploy.DATA / "promotion.sqlite3", bundle / "before" / "promotion.sqlite3")
            link = dict(link=str(deploy.CURRENT), before=str(previous), after=str(folder / "runtime"))
            deploy.write_manifest(bundle, dict(commit=commit, base=base, link=link, paths=hashes,
                                               files=files, generator=pins))
            bundle.rename(folder)
    manifest = json.loads((folder / "manifest.json").read_text())
    check_imports(folder / "runtime", manifest["paths"])


def direction(folder, rollback):
    record = json.loads((folder / "manifest.json").read_text())
    which = "before" if rollback else "after"
    runtime = Path(record["link"][which])
    for rel, sides in record["paths"].items():
        if deploy.blob(runtime / rel) != sides[which]:
            raise RuntimeError("changed switch target: " + rel)
    if not rollback:
        for rel, pin in record["generator"]["packages"].items():
            p = runtime / rel
            if not p.is_symlink() or str(p.resolve()) != pin["target"] or digest_tree(p.resolve()) != pin["digest"]:
                raise RuntimeError("pinned TT provider dependency changed: " + rel)
    return record, runtime


def unit(unit_name, field):
    return subprocess.check_output(["systemctl", "show", unit_name, "--property=" + field, "--value"], text=True).strip()


def timer_states():
    return {t: unit(t, "ActiveState") for t in TIMERS}


def timer_receipts():
    result = {}
    for name in TIMERS:
        service = name.removesuffix(".timer") + ".service"
        result[name] = dict(active=unit(name, "ActiveState"), state=unit(name, "SubState"),
                            next_realtime=unit(name, "NextElapseUSecRealtime"),
                            next_monotonic=unit(name, "NextElapseUSecMonotonic"),
                            worker=unit(service, "ActiveState"), last_result=unit(service, "Result"),
                            last_exit=unit(service, "ExecMainExitTimestamp"))
    return result


def api_cwd():
    pid = int(unit(API, "MainPID"))
    return Path("/proc", str(pid), "cwd").resolve() if pid else None


def verify(folder, rollback=False):
    record, runtime = direction(folder, rollback)
    if deploy.CURRENT.resolve(strict=True) != runtime or api_cwd() != runtime:
        raise RuntimeError("TT promotion API is not serving the selected release")
    for entry in record["files"]:
        if deploy.blob(Path(entry["target"])) != entry["before" if rollback else "after"]:
            raise RuntimeError("TT static verification failed: " + entry["target"])
    wait_health()
    return dict(commit=record["commit"], runtime=str(runtime), api_pid=unit(API, "MainPID"), timers=timer_receipts())


def switch(folder, rollback):
    record, runtime = direction(folder, rollback)
    tag = "rollback" if rollback else "activate"
    if str(deploy.CURRENT.resolve(strict=True)) not in (record["link"]["before"], record["link"]["after"]):
        raise RuntimeError("a later TT deployment is active")
    for entry in record["files"]:
        if deploy.blob(Path(entry["target"])) not in (entry["before"], entry["after"]):
            raise RuntimeError("a later static deployment is active: " + entry["target"])
    baseline = folder / (tag + "-schedulers-before.json")
    timer_baseline = folder / (tag + "-promotion-timers-before.json")
    if deploy.CURRENT.resolve() != runtime or not (baseline.is_file() and timer_baseline.is_file()):
        deploy.run("python3", HEALTH, "snapshot", "--lane", "tt", "--output", baseline)
        deploy.atomic(timer_baseline, deploy.json_bytes(timer_states()), 0o600)
    before = json.loads(timer_baseline.read_text())
    try:
        # Only the API is persistent. Running publish/copy oneshots finish in their original cwd.
        if not rollback:
            deploy.run("runuser", "-u", "tt-post", "--", "/usr/bin/python3", "-B", "-c",
                       "from features.tt_promotion.pub_store import install;import sys;install(sys.argv[1])",
                       deploy.DATA / "promotion.sqlite3", cwd=runtime)
        deploy.switch_link(record["link"], rollback)
        if api_cwd() != runtime:
            deploy.run("systemctl", "restart", API)
        wait_health()
        for entry in record["files"]:
            deploy.file_switch(entry, folder, rollback)
    finally:
        for timer, state in before.items():
            if state == "active" and unit(timer, "ActiveState") != "active":
                deploy.run("systemctl", "start", timer)
        deploy.run("python3", HEALTH, "restore", "--baseline", baseline, "--wait-seconds", "25",
                   "--output", folder / (tag + "-schedulers-after.json"))
    result = verify(folder, rollback)
    deploy.atomic(folder / (tag + "-result.json"), deploy.json_bytes(result), 0o600)
    print(json.dumps(result))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("stage", "backup-legacy", "activate", "verify", "rollback"))
    parser.add_argument("commit", help="exact GitHub commit checked out on this host")
    args = parser.parse_args()
    if git("rev-parse", "HEAD") != args.commit:
        raise RuntimeError("source checkout does not match the requested GitHub commit")
    uuid = subprocess.check_output(["findmnt", "-n", "-o", "UUID", "--target", "/mnt/data-disk"], text=True).strip()
    if uuid != "3e8ac4e8-7770-456d-9e89-2ec5dd405fa8" or not Path("/mnt/data-disk").is_mount():
        raise RuntimeError("expected mounted data disk")
    ROOT.mkdir(mode=0o755, exist_ok=True)
    folder = ROOT / args.commit
    with (deploy.DEPLOY / "promotion-update.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if args.action == "stage":
            stage(folder, args.commit)
        elif args.action == "backup-legacy":
            ledger_backup(LEGACY_DB, folder / "before" / LEGACY_DB.name)
        elif args.action == "verify":
            print(json.dumps(verify(folder)))
        else:
            switch(folder, args.action == "rollback")
    print(args.action, folder)


if __name__ == "__main__":
    main()
