"""Verify the existing immutable prepared-media URL prefix for the new app.

Uploads only TikTok's public verification text. Does not publish any video.
Run from a verified GitHub checkout on the CPU server; secrets stay in memory.
"""
import json
import os
from pathlib import Path
import re
import subprocess
from urllib.request import Request, urlopen
from urllib.parse import urlencode
from qcloud_cos import CosConfig, CosS3Client

PREFIX = "https://socialkit-cdn.yingliang.tech/ads-ai/tt-post-prepared/"
ROOT = "https://business-api.tiktok.com/open_api/v1.3/"


def env(unit):
    pid = subprocess.check_output(["systemctl", "show", unit, "-p", "MainPID", "--value"], text=True).strip()
    return dict(line.split("=", 1) for line in Path("/proc", pid, "environ").read_text().split("\0") if "=" in line)


def call(action, body=None, params=None):
    req = Request(ROOT + "business/property/" + action + "/" + ("?" + urlencode(params) if params else ""),
                  data=json.dumps(body).encode() if body else None, headers={"Content-Type": "application/json"})
    with urlopen(req, timeout=25) as response:
        result = json.load(response)
    if result.get("code") != 0:
        raise RuntimeError("TikTok property code=" + str(result.get("code")) + " request=" + str(result.get("request_id", "")))
    return result["data"]


def main():
    accounts, storage = env("tt-accounts.service"), env("drama-material-api.service")
    credentials = dict(app_id=accounts["TT_ACCOUNTS_CLIENT_ID"], secret=accounts["TT_ACCOUNTS_CLIENT_SECRET"])
    body = dict(credentials, url_property_meta=dict(property_type=2, url=PREFIX))
    items = call("list", params=credentials).get("url_property_info_list", [])
    info = next((v for v in items if v.get("url") == PREFIX), None)
    if not info:
        info = call("add", body=body)["url_property_info"]
    if info.get("url") != PREFIX or not re.fullmatch(r"[A-Za-z0-9_-]+\.txt", info.get("file_name", "")):
        raise RuntimeError("Unexpected verification property")
    if info.get("property_status") != 1:
        if storage["COS_BUCKET"] != "ads-ai-1306474899" or storage["COS_REGION"] != "ap-hongkong":
            raise RuntimeError("Storage configuration changed; recheck CDN origin")
        client = CosS3Client(CosConfig(Region=storage["COS_REGION"], SecretId=storage["COS_SECRET_ID"],
                                      SecretKey=storage["COS_SECRET_KEY"], Scheme="https"), retry=0)
        client.put_object(Bucket=storage["COS_BUCKET"], Key="ads-ai/tt-post-prepared/" + info["file_name"],
                          Body=info["signature"].encode(), ContentType="text/plain", CacheControl="public, max-age=300")
        with urlopen(PREFIX + info["file_name"], timeout=25) as response:
            if response.read().decode() != info["signature"]:
                raise RuntimeError("Public verification file mismatch")
        info = call("verify", body=body)["url_property_info"]
    if info.get("property_status") != 1:
        raise RuntimeError("Media URL property verification incomplete")
    # A public capability receipt, not a credential. Keep alongside the isolated app state.
    target = Path("/mnt/data-disk/tt-accounts/state/media-property.json")
    target.write_text(json.dumps(dict(app_id=credentials["app_id"], url=PREFIX, property_status=1)))
    import pwd
    user = pwd.getpwnam("tt-accounts")
    os.chown(target, user.pw_uid, user.pw_gid)
    target.chmod(0o600)
    print(json.dumps(dict(verified=True, url=PREFIX, property_status=1)))


if __name__ == "__main__":
    main()
