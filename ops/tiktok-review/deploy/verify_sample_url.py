"""Verify only /tiktok-review/ using the approved app, without a TikTok user token."""
import json
import os
import pwd
import re
import sys
from pathlib import Path
from urllib.request import urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from server import ReviewError, TikTokClient

env = dict(line.split("=", 1) for line in Path("/etc/tiktok-review.env").read_text().splitlines() if "=" in line and not line.startswith("#"))
prefix = env["REVIEW_ORIGIN"].rstrip("/") + "/tiktok-review/"
body = {"app_id": env["TT_REVIEW_CLIENT_ID"], "secret": env["TT_REVIEW_CLIENT_SECRET"], "url_property_meta": {"property_type": 2, "url": prefix}}
target = Path("/mnt/data-disk/tiktok-review/state/url-property.json")
client = TikTokClient()
try:
    existing = json.loads(target.read_text()) if target.exists() else {}
    if existing.get("app_id") == body["app_id"] and existing.get("url") == prefix:
        info = existing
    else:
        result = client.call("business/property/add/", body=body)
        info = result["url_property_info"]
        info.update(app_id=body["app_id"], request_id=result.get("_request_id", ""))
    if info.get("url") != prefix or not re.fullmatch(r"[A-Za-z0-9_-]+\.txt", info.get("file_name", "")):
        raise SystemExit("Unexpected verification URL or file name")
    def save(value):
        candidate = target.with_suffix(".json.next")
        candidate.write_text(json.dumps(value))
        candidate.chmod(0o600)
        user = pwd.getpwnam("tiktok-review")
        os.chown(candidate, user.pw_uid, user.pw_gid)
        os.replace(candidate, target)
    save(info)
    with urlopen(prefix + info["file_name"], timeout=20) as response:
        if response.status != 200 or response.read().decode() != info["signature"]:
            raise SystemExit("Public signature file did not match")
    result = client.call("business/property/verify/", body=body)
    verified = result["url_property_info"]
    if verified.get("url") != prefix or verified.get("property_status") != 1:
        raise SystemExit("TikTok has not verified the sample URL prefix")
    info.update(verified, request_id=result.get("_request_id", ""))
    save(info)
    print(json.dumps({"verified": True, "url": prefix, "property_status": 1, "request_id": info["request_id"]}))
except ReviewError as exc:
    print(json.dumps({"verified": False, "error": exc.code, "platform_code": exc.platform_code, "request_id": exc.request_id}))
    raise SystemExit(1)
