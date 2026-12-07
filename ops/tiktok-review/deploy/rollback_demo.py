"""Return only the isolated review service to a prior demo release; preserve its ledger."""
import argparse
import datetime
import json
import os
import re
import shutil
import sqlite3
import subprocess
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument("--previous", required=True, help="Full Git commit of the prior review release")
args = parser.parse_args()
if not re.fullmatch(r"[0-9a-f]{40}", args.previous):
    raise SystemExit("Supply the exact prior Git commit")
previous = Path("/opt/tiktok-review/releases") / args.previous
if not (previous / "server.py").is_file():
    raise SystemExit("The prior release is not installed")
state = Path("/mnt/data-disk/tiktok-review/state/review.sqlite3")
if state.exists():
    with sqlite3.connect(str(state)) as db:
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "retained_accounts" in tables and db.execute("SELECT COUNT(*) FROM retained_accounts").fetchone()[0]:
            raise SystemExit("Retained account grants exist. Keep the authorization-retention server; use a compatible rollback without restoring state.")
stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
backup = Path("/mnt/data-disk/tiktok-review/backups") / (stamp + "-before-rollback")
backup.mkdir(parents=True, mode=0o700)
env_path = Path("/etc/tiktok-review.env")
shutil.copy2(env_path, backup / env_path.name)
settings = dict(line.split("=", 1) for line in env_path.read_text().splitlines() if "=" in line and not line.startswith("#"))
# Older releases assume a slash callback. Disable their OAuth, preserving all runtime data.
for key in ("TT_REVIEW_CLIENT_ID", "TT_REVIEW_CLIENT_SECRET", "TT_REVIEW_AUTHORIZATION_URL"):
    settings[key] = ""
settings["REVIEW_VERSION"] = args.previous
temp = env_path.with_suffix(".env.next")
temp.write_text("\n".join(k + "=" + v for k, v in settings.items()) + "\n")
temp.chmod(0o600)
os.replace(temp, env_path)
current = Path("/opt/tiktok-review/current")
candidate = current.with_name("current.rollback")
candidate.symlink_to(previous)
os.replace(candidate, current)
subprocess.check_call(["systemctl", "restart", "tiktok-review.service"])
print(json.dumps({"restored_demo_release": args.previous, "backup": str(backup), "state_preserved": True}))
