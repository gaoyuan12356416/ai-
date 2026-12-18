#!/bin/bash
# Install alongside the deployment manifest as rollback.sh (mode 0700).
set -eu
exec /usr/bin/python3 - "$(dirname -- "$0")" "$@" <<'PY'
import fcntl
import json
import os
from pathlib import Path
import sys

deployment = Path(sys.argv[1]).resolve()
if sys.argv[2:] not in ([], ["--check"]):
    raise SystemExit("usage: rollback.sh [--check]")
manifest = json.loads((deployment / "manifest.json").read_text())
root = Path("/mnt/data-disk/codex-accounts")
current = Path("/opt/codex-account-watch/current")
previous = Path(manifest["previousRelease"]).resolve(strict=True)
with (root / "watch.lock").open("a+") as lock:
    fcntl.flock(lock, fcntl.LOCK_EX)
    if current.resolve() == previous:
        print("Previous release already active.")
        raise SystemExit(0)
    if current.resolve() != Path(manifest["release"]).resolve(strict=True):
        raise SystemExit("Another release is active. Check the deployment history.")
    state = json.loads((root / "state.json").read_text())
    if state.get("pendingSwitch") or state["active"] not in ("new", "original"):
        raise SystemExit("Wait for the watcher to finish a handoff to new or original before rollback.")
    if not (previous / "scripts/codex_account_watch.py").is_file():
        raise SystemExit("Previous watcher is unavailable.")
    if sys.argv[2:] == ["--check"]:
        print("Rollback ready. Current accounts, credentials and receipts will be retained.")
    else:
        swap = current.with_name(".rollback-" + str(os.getpid()))
        swap.symlink_to(manifest["previousRelease"])
        os.replace(swap, current)
        print("Restored previous watcher for the next timer tick.")
PY
