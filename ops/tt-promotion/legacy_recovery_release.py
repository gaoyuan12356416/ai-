"""Install the receipt-only timer independently from the TikTok publishing service."""

import argparse
import fcntl
import json
from pathlib import Path
import subprocess
import tempfile

import deploy
from receipt_copy_release import LEGACY_DB, git, ledger_backup


ROOT = Path("/mnt/data-disk/tt-legacy-receipts-releases")
STATE = Path("/mnt/data-disk/tt-legacy-receipts")
BASENAME = "tt-promotion-legacy-receipts"
SERVICE, TIMER = BASENAME + ".service", BASENAME + ".timer"
OP = "ops/tt-promotion/"
RUNNER = "legacy_recovery.py"


def committed(sha, rel):
    return subprocess.check_output(["git", "-C", str(deploy.SRC), "show", sha + ":" + OP + rel])


def state(prop):
    return subprocess.run(["systemctl", "show", "--value", "-p", prop, TIMER],
                          stdout=subprocess.PIPE, text=True, check=False).stdout.strip()


def stage(folder, sha):
    if (folder / "manifest.json").is_file():
        return
    script = committed(sha, RUNNER)
    compile(script, RUNNER, "exec")
    units = {
        SERVICE: committed(sha, "legacy-units/" + SERVICE + ".in").replace(
            b"@RECOVERY_SCRIPT@", str(folder / RUNNER).encode()),
        TIMER: committed(sha, "legacy-units/" + TIMER),
    }
    with tempfile.TemporaryDirectory(prefix=".stage-", dir=ROOT) as temp:
        bundle = Path(temp) / "release"
        bundle.mkdir(mode=0o755)
        for name in ("before", "stage"):
            (bundle / name).mkdir(mode=0o700)
        deploy.atomic(bundle / RUNNER, script)
        files = []
        for i, (unit, body) in enumerate(units.items()):
            target = deploy.ETC / unit
            if target.is_symlink():
                raise RuntimeError("inspect an aliased or masked systemd unit: " + unit)
            original = deploy.read(target)
            if original is not None:
                deploy.atomic(bundle / "before" / str(i), original, 0o600)
            deploy.atomic(bundle / "stage" / str(i), body)
            files.append(dict(index=i, target=str(target), before=deploy.blob(target), after=deploy.sha(body)))
        deploy.write_manifest(bundle, dict(commit=sha, script_sha256=deploy.sha(script), units=files,
                                           was_enabled=state("UnitFileState"), was_active=state("ActiveState")))
        bundle.rename(folder)


def check_files(folder, record, side):
    if deploy.blob(folder / RUNNER) != record["script_sha256"]:
        raise RuntimeError("receipt checker source hash mismatch")
    for entry in record["units"]:
        if deploy.blob(Path(entry["target"])) not in {entry[k] for k in side}:
            raise RuntimeError("preserving a later receipt checker configuration: " + entry["target"])


def switch(folder, rollback):
    record = json.loads((folder / "manifest.json").read_text())
    check_files(folder, record, ("before", "after"))
    new_timer = record["units"][1]["before"] is None
    if rollback and new_timer and deploy.blob(deploy.ETC / TIMER) == record["units"][1]["after"]:
        # Disabling the trigger leaves an already-running readback unit and its locks alone.
        deploy.run("systemctl", "disable", "--now", TIMER)
    if not rollback:
        STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    for entry in record["units"]:
        deploy.file_switch(entry, folder, rollback)
    deploy.run("systemctl", "daemon-reload")
    if not rollback and new_timer:
        deploy.run("systemctl", "enable", "--now", TIMER)
    elif not new_timer and record["was_active"] == "active" and state("ActiveState") != "active":
        deploy.run("systemctl", "start", TIMER)
    side = "before" if rollback else "after"
    check_files(folder, record, (side,))
    summary = dict(commit=record["commit"], action="rollback" if rollback else "install",
                   enabled=state("UnitFileState"), active=state("ActiveState"),
                   next_monotonic=state("NextElapseUSecMonotonic"))
    if not rollback and (new_timer or record["was_active"] == "active") and summary["active"] != "active":
        raise RuntimeError("receipt checker timer did not start")
    deploy.atomic(folder / (summary["action"] + "-result.json"), deploy.json_bytes(summary), 0o600)
    print(json.dumps(summary))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("stage", "backup", "install", "verify", "rollback"))
    parser.add_argument("commit")
    args = parser.parse_args()
    if git("rev-parse", "HEAD") != args.commit:
        raise RuntimeError("source checkout does not match the requested commit")
    if not Path("/mnt/data-disk").is_mount() or subprocess.check_output(
        ["findmnt", "-n", "-o", "UUID", "--target", "/mnt/data-disk"], text=True
    ).strip() != "3e8ac4e8-7770-456d-9e89-2ec5dd405fa8":
        raise RuntimeError("expected mounted data disk")
    ROOT.mkdir(mode=0o755, exist_ok=True)
    folder = ROOT / args.commit
    with (ROOT / "release.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if args.action in ("stage", "backup", "install"):
            stage(folder, args.commit)
        if args.action == "backup":
            for db in (LEGACY_DB, Path("/mnt/data-disk/tt-post-publisher/tt-post.sqlite3")):
                ledger_backup(db, folder / "before" / db.name)
        elif args.action == "verify":
            rec = json.loads((folder / "manifest.json").read_text())
            check_files(folder, rec, ("after",))
            print(json.dumps({key: state(key) for key in (
                "UnitFileState", "ActiveState", "SubState", "NextElapseUSecMonotonic")}))
        elif args.action in ("install", "rollback"):
            switch(folder, args.action == "rollback")
    print(args.action, folder)


if __name__ == "__main__":
    main()
