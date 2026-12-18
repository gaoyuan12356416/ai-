#!/usr/bin/env python3
"""2026-12-18 CPU install. Run from the verified two-commit export, never against a development tree."""
from contextlib import closing
from pathlib import Path
import json
import os
import pwd
import shutil
import sqlite3
import subprocess
import sys
import time

CODE = Path(__file__).resolve().parents[2]
ROOT = CODE.parent
sys.path.insert(0, str(CODE))
from features import codex_meter as meter

TT = Path("/opt/tt-promotion/current")
NODE = Path("/mnt/data-disk/pipeline-node-io-20261211/worker/candidate")
MOBO = Path("/opt/mobo-ai-cut/current")
CLI = Path("/usr/local/bin/codex-project-usage")
BEFORE = Path("/mnt/data-disk/mobo-ai-cut/releases/e4444060424f908eb53d5bd4a68c38070b2fc041")
TT_BASE = Path("/mnt/data-disk/tt-promotion-releases/20261216-ports-cde5e09b/runtime")
METER = "features/codex_meter.py"
TT_FILE = "features/tt_promotion/pub_copy.py"
YT_FILE = "features/youtube_auto_publish/worker_runtime.py"
ORIGINAL = {TT_FILE: "4142e3077c86a846aec5d858db3b88561aec6abd",
            YT_FILE: "8ea1292ea7092cc6790a5fe0487a2c9a9cbcf1b7"}
BACKUP = ROOT / "before"
M = CODE / "tools/mobo_ai_cut"
NEW = BEFORE.parent / (ROOT/"mobo.sha").read_text().strip()
COMMAND = CODE / "scripts/codex_project_usage.py"


def git_hash(f):
    return subprocess.check_output(["git","hash-object",str(f)]).decode().strip()


def require(condition, explanation):
    if not condition:
        raise RuntimeError(explanation)


def install_file(src, dst):
    tmp = dst.with_name("." + dst.name + ".usage." + str(os.getpid()))
    shutil.copy2(src, tmp)
    if src.parent != BACKUP:
        tmp.chmod(0o644)
    os.replace(tmp, dst)


def switch(link, target):
    tmp = link.with_name("." + link.name + ".usage." + str(os.getpid()))
    tmp.symlink_to(target)
    os.replace(tmp, link)


def preflight():
    require(TT.resolve() == TT_BASE and MOBO.resolve() == BEFORE, "active release changed")
    require(git_hash(BEFORE/"mobo_editor.py") == "2cb7574a0bb9118b652182df1834674c6daa95ad",
            "editing baseline changed")
    require((M/"codex_meter.py").read_bytes() == (CODE/METER).read_bytes(), "meter versions differ")
    for base, path in ((TT_BASE, TT_FILE), (NODE, YT_FILE)):
        require(git_hash(base/path) == ORIGINAL[path], "installed source changed: "+path)
        require(not os.path.lexists(base/METER), "meter already present")
    require(not os.path.lexists(CLI) and not NEW.exists(), "check previous installation")
    for f in (COMMAND, CODE/METER, CODE/TT_FILE, CODE/YT_FILE, M/"mobo_editor.py"):
        compile(f.read_bytes(), str(f), "exec")
    print("baselines and Python sources OK")


def activate():
    preflight()
    BACKUP.mkdir(mode=0o700)
    for base, path in ((TT_BASE, TT_FILE), (NODE, YT_FILE)):
        shutil.copy2(base/path, BACKUP/Path(path).name)
    (BACKUP/"mobo-target").write_text(str(BEFORE))
    (BACKUP/"tt-target").write_text(str(TT_BASE))
    shutil.copytree(BEFORE, NEW, symlinks=True, ignore=shutil.ignore_patterns("__pycache__"))
    for name in ("mobo_editor.py", "codex_meter.py"):
        install_file(M/name, NEW/name)
    print("backed up", BACKUP, "mobo previous", BEFORE)
    for key, path in meter.LEDGERS.items():
        require(not os.path.lexists(path), "unexpected previous ledger "+key)
        meter.initialize(path)
        path.chmod(0o600)
        if key == "youtube":
            user = pwd.getpwnam("pipeline-worker")
            os.chown(path, user.pw_uid, user.pw_gid)
        with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True)) as db:
            require(db.execute("PRAGMA quick_check").fetchone()[0] == "ok", "ledger check")
    COMMAND.chmod(0o750)
    switch(CLI, COMMAND)
    for base,path in ((TT_BASE,TT_FILE),(NODE,YT_FILE)):
        require(git_hash(base/path) == ORIGINAL[path], "concurrent source change")
        install_file(CODE/METER, base/METER)
        install_file(CODE/path, base/path)
        require(git_hash(base/path) == git_hash(CODE/path), "file verification")
    require(MOBO.resolve() == BEFORE, "editing release changed")
    switch(MOBO, NEW)
    (ROOT/"activated").write_text(str(time.time()))
    print("installed", CLI, NEW, TT_BASE, NODE, flush=True)


def rollback():
    # Never revert a newer source or overwrite a newer symlink. No DB/receipt changes.
    require(BACKUP.is_dir(), "no backup directory")
    if MOBO.resolve() == NEW:
        switch(MOBO, BEFORE)
    for base, path in ((TT_BASE,TT_FILE),(NODE,YT_FILE)):
        previous = BACKUP/Path(path).name
        current = git_hash(base/path)
        if current == git_hash(CODE/path):
            require(git_hash(previous) == ORIGINAL[path], "unexpected backup")
            install_file(previous, base/path)
        elif current != ORIGINAL[path]:
            print("preserving later code", base/path)
            continue
        # Keep the importable helper until all old code has finished naturally.
    if CLI.is_symlink() and CLI.resolve() == COMMAND:
        CLI.unlink()
    print("restored original code; retained all usage ledgers and in-flight receipts")


if __name__ == "__main__":
    os.umask(0o077)
    require(ROOT.parent == Path("/mnt/data-disk/codex-project-usage"), "unverified export root")
    {"check": preflight, "activate": activate, "rollback": rollback}[sys.argv[1]]()
