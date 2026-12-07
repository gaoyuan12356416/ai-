"""Configure only the dedicated review service; credentials are supplied privately."""
import argparse
import datetime
import hashlib
import json
import os
import secrets
import shutil
import subprocess
import time
from pathlib import Path
from urllib.parse import urlencode

parser = argparse.ArgumentParser()
parser.add_argument("--credentials-file", required=True)
args = parser.parse_args()
if subprocess.check_output(["findmnt", "-n", "-o", "UUID", "/mnt/data-disk"], text=True).strip() != "3e8ac4e8-7770-456d-9e89-2ec5dd405fa8":
    raise SystemExit("Expected data disk is not mounted")
root = Path("/mnt/data-disk/tiktok-review")
env_path = Path("/etc/tiktok-review.env")
settings = dict(line.split("=", 1) for line in env_path.read_text().splitlines() if "=" in line and not line.startswith("#"))
credentials = json.loads(Path(args.credentials_file).read_text())
app_id, secret = credentials["client_id"], credentials["client_secret"]
if not app_id.isdigit() or len(secret) < 24 or any(c.isspace() for c in secret):
    raise SystemExit("Invalid application credentials")
backup = root / "backups" / (datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-oauth-config")
backup.mkdir(parents=True, mode=0o700)
shutil.copy2(env_path, backup / env_path.name)
callback = settings["REVIEW_ORIGIN"].rstrip("/") + "/tt-oauth/callback"
authorization = "https://www.tiktok.com/v2/auth/authorize?" + urlencode({
    "client_key": app_id,
    "scope": "user.info.basic,user.info.username,user.info.stats,user.info.profile,user.account.type,video.publish",
    "response_type": "code", "redirect_uri": callback})
private = root / "private"
private.mkdir(exist_ok=True, mode=0o700)
delivery_file = private / "integration-access.json"
if delivery_file.exists():
    delivery = json.loads(delivery_file.read_text())
    if delivery["expires"] <= time.time():
        raise SystemExit("Existing invitation expired; explicitly rotate the test invitation before reconfiguration")
else:
    invitation = secrets.token_urlsafe(32)
    delivery = {"url": settings["REVIEW_ORIGIN"].rstrip("/") + "/tiktok-review/test#invite=" + invitation,
                "invite_hash": hashlib.sha256(invitation.encode()).hexdigest(), "expires": int(time.time()) + 14 * 86400,
                "note": "Private integration test link. Share only with authorized test account holders."}
    delivery_file.write_text(json.dumps(delivery, indent=2))
    delivery_file.chmod(0o600)
settings.update(TT_REVIEW_CLIENT_ID=app_id, TT_REVIEW_CLIENT_SECRET=secret,
                TT_REVIEW_AUTHORIZATION_URL=authorization, TT_REVIEW_REDIRECT_URI=callback,
                TT_TEST_INVITE_HASH=delivery["invite_hash"], TT_TEST_INVITE_EXPIRES=str(delivery["expires"]))
candidate = env_path.with_suffix(".env.next")
candidate.write_text("\n".join(k + "=" + v for k, v in settings.items()) + "\n")
candidate.chmod(0o600)
os.replace(candidate, env_path)
print(json.dumps({"configured": True, "app_id": app_id, "callback": callback, "backup": str(backup), "invitation_file": str(delivery_file), "expires": delivery["expires"]}))
