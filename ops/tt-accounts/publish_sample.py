"""Operator-only, single-post production smoke test; dry run unless --execute.

Uses the new approved application's existing production grant. Does not import
accounts into another portal/publisher, alter schedules, or restart services.
Credentials are kept in process memory. Every external write is recorded before
submission; repeated/uncertain submissions reuse their original receipt.
"""
import argparse
import hashlib
import json
import os
import re
import sqlite3
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from cryptography.fernet import Fernet

APP_ID = "7715372359020085266"
SAMPLE_URL = "https://ai.yingliangads.com/tiktok-review/sample.mp4"
SAMPLE_SHA256 = "8a938ee17b361ed256cf6a8cb7974aa4d603ccc307b94524b4b4bdb4bebc1886"
CAPTION = "[TEST] TikTok API publishing integration test. Original 8-second demo from Yingliang."
OPTIONS = {"disable_comment": False, "disable_duet": True, "disable_stitch": True,
           "is_brand_organic": False, "is_branded_content": False, "is_ai_generated": False}
API_ROOT = "https://business-api.tiktok.com/open_api/v1.3/"


class TestError(Exception):
    def __init__(self, code, request_id="", platform_code=""):
        self.code, self.request_id, self.platform_code = code, request_id, platform_code


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class Client:
    def call(self, endpoint, token, body=None, params=None):
        if endpoint not in {"business/video/publish/", "business/publish/status/"}:
            raise TestError("unsupported_endpoint")
        url = API_ROOT + endpoint + ("?" + urlencode(params) if params else "")
        req = Request(url, data=json.dumps(body).encode() if body is not None else None,
                      headers={"Content-Type": "application/json", "Access-Token": token})
        try:
            with build_opener(ProxyHandler({}), NoRedirect()).open(req, timeout=25) as response:
                raw = response.read(1024 * 1024 + 1)
                if len(raw) > 1024 * 1024:
                    raise ValueError("oversize")
                result = json.loads(raw)
        except (HTTPError, URLError, OSError, ValueError):
            raise TestError("transport_outcome_unknown") from None
        if not isinstance(result, dict) or "code" not in result:
            raise TestError("unrecognized_response")
        request_id = re.sub(r"[^0-9A-Za-z_-]", "", str(result.get("request_id", "")))[:160]
        if result["code"] != 0:
            platform_code = re.sub(r"[^0-9A-Za-z_-]", "", str(result["code"]))[:32]
            raise TestError("platform_rejected", request_id, platform_code)
        data = result.get("data") or {}
        if not isinstance(data, dict):
            raise TestError("unrecognized_response", request_id)
        return {**data, "_request_id": request_id}


class Ledger:
    def __init__(self, path):
        self.path = Path(path)
        with self.db() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS receipts (
                operation TEXT PRIMARY KEY, fingerprint TEXT NOT NULL,
                account_key TEXT NOT NULL, account_id TEXT NOT NULL, username TEXT NOT NULL,
                sample_sha256 TEXT NOT NULL, caption TEXT NOT NULL, options TEXT NOT NULL,
                status TEXT NOT NULL, share_id TEXT NOT NULL DEFAULT '',
                request_id TEXT NOT NULL DEFAULT '', platform_code TEXT NOT NULL DEFAULT '',
                post_ids TEXT NOT NULL DEFAULT '[]', reason TEXT NOT NULL DEFAULT '',
                created REAL NOT NULL, updated REAL NOT NULL)""")
        self.path.chmod(0o600)

    @contextmanager
    def db(self):
        db = sqlite3.connect(str(self.path), timeout=10)
        db.row_factory = sqlite3.Row
        try:
            yield db
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    def get(self, operation):
        with self.db() as db:
            row = db.execute("SELECT * FROM receipts WHERE operation=?", (operation,)).fetchone()
        return dict(row) if row else None

    def reserve(self, operation, account):
        account_key = hashlib.sha256((APP_ID + ":" + account["open_id"]).encode()).hexdigest()
        fingerprint = hashlib.sha256(json.dumps([account_key, SAMPLE_SHA256, CAPTION, OPTIONS], sort_keys=True).encode()).hexdigest()
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            previous = db.execute("SELECT * FROM receipts WHERE operation=?", (operation,)).fetchone()
            if previous:
                if previous["fingerprint"] != fingerprint:
                    raise TestError("operation_conflict")
                return dict(previous), False
            previous = db.execute("SELECT * FROM receipts WHERE account_key=? AND sample_sha256=? AND status NOT IN ('REJECTED','FAILED') ORDER BY created DESC LIMIT 1",
                                  (account_key, SAMPLE_SHA256)).fetchone()
            if previous:
                return dict(previous), False
            now = time.time()
            db.execute("INSERT INTO receipts(operation,fingerprint,account_key,account_id,username,sample_sha256,caption,options,status,created,updated) VALUES(?,?,?,?,?,?,?,?,'SUBMITTING',?,?)",
                       (operation, fingerprint, account_key, account["id"], account["username"], SAMPLE_SHA256, CAPTION, json.dumps(OPTIONS), now, now))
        return self.get(operation), True

    def update(self, operation, **values):
        allowed = {"status", "share_id", "request_id", "platform_code", "post_ids", "reason"}
        if not values or set(values) - allowed:
            raise ValueError("Invalid receipt update")
        values["updated"] = time.time()
        with self.db() as db:
            db.execute("UPDATE receipts SET " + ",".join(key + "=?" for key in values) + " WHERE operation=?", (*values.values(), operation))


def submit(ledger, client, account, grant, operation):
    receipt, new = ledger.reserve(operation, account)
    if not new:
        return receipt, False
    try:
        result = client.call("business/video/publish/", grant["access_token"], body={
            "business_id": account["open_id"], "video_url": SAMPLE_URL,
            "post_info": {"caption": CAPTION, **OPTIONS}})
        share_id = str(result.get("share_id") or "")[:250]
        ledger.update(operation, status="PROCESSING" if share_id else "OUTCOME_UNKNOWN",
                      share_id=share_id, request_id=result.get("_request_id", ""), reason="" if share_id else "missing_share_id")
    except Exception as exc:
        rejected = isinstance(exc, TestError) and exc.code == "platform_rejected"
        ledger.update(operation, status="REJECTED" if rejected else "OUTCOME_UNKNOWN",
                      reason="platform_rejected" if rejected else "submission_outcome_unknown",
                      request_id=getattr(exc, "request_id", ""), platform_code=getattr(exc, "platform_code", ""))
    return ledger.get(operation), True


def reconcile(ledger, client, account, grant, receipt):
    account_key = hashlib.sha256((APP_ID + ":" + account["open_id"]).encode()).hexdigest()
    if receipt["account_id"] != account["id"] or receipt["account_key"] != account_key:
        raise TestError("receipt_account_mismatch")
    if (not receipt["share_id"] or receipt["status"] in ("REJECTED", "FAILED") or
            receipt["status"] == "PUBLISH_COMPLETE" and json.loads(receipt["post_ids"])):
        return receipt
    result = client.call("business/publish/status/", grant["access_token"],
                         params={"business_id": account["open_id"], "publish_id": receipt["share_id"]})
    status = str(result.get("status") or "")
    if status not in {"PROCESSING_DOWNLOAD", "PUBLISH_COMPLETE", "FAILED", "SEND_TO_USER_INBOX"}:
        raise TestError("unrecognized_publish_status", result.get("_request_id", ""))
    returned_ids = result.get("post_ids", [])
    if not isinstance(returned_ids, list):
        raise TestError("unrecognized_publish_status", result.get("_request_id", ""))
    ids = [str(x) for x in returned_ids if re.fullmatch(r"\d{1,30}", str(x))] if status == "PUBLISH_COMPLETE" else []
    reason = re.sub(r"[^a-zA-Z0-9 _.-]", "", str(result.get("reason", "")))[:200]
    ledger.update(receipt["operation"], status=status, post_ids=json.dumps(ids), reason=reason)
    return ledger.get(receipt["operation"])


def public_receipt(receipt):
    result = {key: receipt[key] for key in ("operation", "username", "status", "share_id", "request_id", "platform_code", "reason", "created", "updated")}
    result["post_ids"] = json.loads(receipt["post_ids"])
    result["post_urls"] = ["https://www.tiktok.com/@" + receipt["username"] + "/video/" + pid for pid in result["post_ids"]]
    return result


def read_account(db_path, username):
    with sqlite3.connect("file:" + str(db_path) + "?mode=ro", uri=True) as db:
        db.row_factory = sqlite3.Row
        rows = db.execute("SELECT * FROM accounts WHERE client_id=? AND lower(ltrim(username,'@'))=? AND disconnected=0",
                          (APP_ID, username.lower())).fetchall()
    if len(rows) != 1:
        raise TestError("account_not_authorized" if not rows else "account_ambiguous")
    return dict(rows[0])


def verify_account(account):
    token = Path("/etc/tt-accounts-internal.token").read_text().strip()
    req = Request("http://127.0.0.1:18981/internal/verify", data=json.dumps({
        "actor": {key: account[key] for key in ("tenant_key", "user_id")}, "account_id": account["id"]}).encode(),
        headers={"Content-Type": "application/json", "Authorization": "Bearer " + token})
    try:
        with build_opener(ProxyHandler({}), NoRedirect()).open(req, timeout=65) as response:
            json.load(response)
    except (HTTPError, URLError, OSError, ValueError):
        raise TestError("account_verification_failed") from None


def validate_publish(account, grant):
    if grant.get("open_id") != account["open_id"] or not grant.get("access_token"):
        raise TestError("grant_identity_mismatch")
    if account["access_expires"] <= time.time() + 60:
        raise TestError("token_expired")
    if "video.publish" not in json.loads(account["scopes"]):
        raise TestError("video_publish_not_granted")
    settings = json.loads(account["settings"])
    if int(settings.get("max_video_post_duration_sec", 0)) < 8:
        raise TestError("video_duration_not_allowed")
    if account["last_error"]:
        raise TestError("account_check_failed")
    info = json.loads(Path("/mnt/data-disk/tiktok-review/state/url-property.json").read_text())
    if info.get("app_id") != APP_ID or info.get("property_status") != 1 or info.get("url") != SAMPLE_URL.rsplit("/", 1)[0] + "/":
        raise TestError("sample_property_unverified")
    with build_opener(ProxyHandler({}), NoRedirect()).open(SAMPLE_URL, timeout=20) as response:
        sample = response.read(2 * 1024 * 1024)
    if hashlib.sha256(sample).hexdigest() != SAMPLE_SHA256:
        raise TestError("sample_content_changed")


def main(argv=None):
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--username", required=True)
    parser.add_argument("--operation", required=True)
    parser.add_argument("--execute", action="store_true", help="Submit one public test post after explicit operator authorization")
    parser.add_argument("--status", action="store_true", help="Read the original receipt; never submits a new post")
    args = parser.parse_args(argv)
    username = args.username.removeprefix("@")
    if not re.fullmatch(r"[A-Za-z0-9_.]{1,24}", username) or not re.fullmatch(r"[A-Za-z0-9_-]{8,100}", args.operation) or args.execute and args.status:
        raise TestError("invalid_arguments")
    env = dict(line.split("=", 1) for line in Path("/etc/tt-accounts.env").read_text().splitlines() if "=" in line and not line.startswith("#"))
    if env.get("TT_ACCOUNTS_CLIENT_ID") != APP_ID:
        raise TestError("unexpected_application")
    if not os.path.ismount("/mnt/data-disk"):
        raise TestError("data_disk_unavailable")
    root = Path(env["TT_ACCOUNTS_DATA_DIR"])
    ledger, receipt = None, None
    if args.status:
        path = root / "publish-tests.sqlite3"
        if not path.exists():
            raise TestError("receipt_not_found")
        ledger = Ledger(path)
        receipt = ledger.get(args.operation)
        if not receipt or receipt["username"].lower() != username.lower():
            raise TestError("receipt_not_found")
        if (not receipt["share_id"] or receipt["status"] in ("REJECTED", "FAILED") or
                receipt["status"] == "PUBLISH_COMPLETE" and json.loads(receipt["post_ids"])):
            print(json.dumps(public_receipt(receipt), ensure_ascii=False))
            return 0
    account = read_account(root / "accounts.sqlite3", username)
    if not args.status or account["access_expires"] < time.time() + 120:
        verify_account(account)
    current = read_account(root / "accounts.sqlite3", username)
    if any(current[key] != account[key] for key in ("id", "open_id", "tenant_key", "user_id")):
        raise TestError("account_changed_during_verification")
    account = current
    grant = json.loads(Fernet(env["TT_ACCOUNTS_ENCRYPTION_KEY"].encode()).decrypt(account["token"].encode()))
    if args.status:
        print(json.dumps(public_receipt(reconcile(ledger, Client(), account, grant, receipt)), ensure_ascii=False))
        return 0
    validate_publish(account, grant)
    if not args.execute:
        print(json.dumps({"ready":True,"username":account["username"],"operation":args.operation,"caption":CAPTION,
                          "sample_url":SAMPLE_URL,"sample_seconds":8,"post_info":OPTIONS,"submitted":False}, ensure_ascii=False))
        return 0
    # Atomic ledger reservation serializes submissions across simultaneous CLI
    # processes; a process crash leaves SUBMITTING and cannot trigger a resend.
    ledger = Ledger(root / "publish-tests.sqlite3")
    receipt, submitted = submit(ledger, Client(), account, grant, args.operation)
    print(json.dumps({**public_receipt(receipt), "submitted_this_run":submitted}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except TestError as exc:
        print(json.dumps({"ok": False, "error": exc.code, "request_id": exc.request_id, "platform_code": exc.platform_code}))
        raise SystemExit(2)
    except Exception as exc:
        # Raw upstream errors and exception messages may include a grant.
        print(json.dumps({"ok": False, "error": "test_unavailable", "exception_type":type(exc).__name__}))
        raise SystemExit(2)
