#!/usr/bin/env python3
"""Read Meta BM accounts and atomically refresh one explicitly scoped ads_ai table."""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import time
from datetime import datetime, timezone
from urllib import error, parse, request


BM_ID = "163392938074395"
TABLE = "ads_ai.facebook_bm_360_accounts"
HOST = "101.32.56.53"
READ_PORT = 63350
WRITE_PORT = 63353
GRAPH_VERSION = "v25.0"
TOKEN_USER_ID = 1
ENV_FILE = "/root/drama_material_service/.env"
STATE_DIR = "/mnt/data-disk/bm360-account-sync/state"


class SyncError(RuntimeError):
    pass


def settings(path):
    config = {}
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        if line.startswith("ADMIN_MAPPING_MYSQL_") and "=" in line:
            key, value = line.split("=", 1)
            config[key] = value.strip().strip('"').strip("'")
    if (config.get("ADMIN_MAPPING_MYSQL_HOST") != HOST
            or config.get("ADMIN_MAPPING_MYSQL_PORT") != str(READ_PORT)):
        raise SyncError("readonly_config_mismatch")
    if not all(config.get("ADMIN_MAPPING_MYSQL_" + k) for k in ("USER", "PASSWORD")):
        raise SyncError("database_credentials_missing")
    return config


def read_rows(config, sql):
    """Every scheduled source/readback connection participates in the SQL FIFO gate."""
    env = dict(os.environ)
    env.pop("SQL_GATE_BYPASS", None)
    env.update(MYSQL_PWD=config["ADMIN_MAPPING_MYSQL_PASSWORD"],
               SQL_GATE_JOB_NAME="bm360-account-sync", SQL_GATE_WAIT_TIMEOUT_SECONDS="60",
               SQL_GATE_EXEC_TIMEOUT_SECONDS="20", SQL_GATE_RETRY_DELAYS_SECONDS="")
    query = "SET SESSION MAX_EXECUTION_TIME=10000; SET SESSION time_zone='+00:00'; SELECT @@read_only;\n" + sql
    result = subprocess.run([
        "/usr/bin/mysql", "--host=" + HOST, "--port=" + str(READ_PORT),
        "--user=" + config["ADMIN_MAPPING_MYSQL_USER"], "--connect-timeout=3",
        "--batch", "--raw", "--skip-column-names", "--default-character-set=utf8mb4",
        "--skip-reconnect"], input=query, text=True, encoding="utf-8", capture_output=True,
        env=env, timeout=90)
    if result.returncode:
        codes = "_".join(re.findall(r"ERROR\s+(\d+)", result.stderr))
        raise SyncError("reader_failed_" + (codes or str(result.returncode)))
    lines = result.stdout.splitlines()
    if not lines or lines[0] != "1":
        raise SyncError("readonly_endpoint_required")
    return [json.loads(line) for line in lines[1:] if line.strip()]


def load_token(config):
    rows = read_rows(config, "SELECT JSON_OBJECT('token',accessToken) "
        "FROM kunlunads_dev.ads_facebook_info WHERE user_id=" + str(TOKEN_USER_ID) +
        " AND accessToken<>'' ORDER BY updated_at DESC,id DESC LIMIT 1;")
    if len(rows) != 1 or not rows[0].get("token"):
        raise SyncError("meta_token_unavailable")
    return rows[0]["token"]


def graph_get(token, path, params):
    # Never put access tokens in URLs, errors, output files, or the destination table.
    url = "https://graph.facebook.com/" + GRAPH_VERSION + "/" + path + "?" + parse.urlencode(params)
    req = request.Request(url, headers={"Authorization": "Bearer " + token}, method="GET")
    try:
        with request.urlopen(req, timeout=45) as response:
            payload = json.load(response)
    except error.HTTPError as exc:
        try:
            detail = json.load(exc).get("error", {})
        except (ValueError, AttributeError):
            detail = {}
        raise SyncError("meta_http_{}_code_{}_subcode_{}".format(
            exc.code, detail.get("code", "unknown"), detail.get("error_subcode", "none"))) from None
    except (error.URLError, TimeoutError, ValueError):
        raise SyncError("meta_transport_or_json_error") from None
    if not isinstance(payload, dict) or payload.get("error"):
        raise SyncError("meta_invalid_response")
    return payload


def collect_accounts(token, get=graph_get):
    business = get(token, BM_ID, {"fields": "id,name"})
    if str(business.get("id")) != BM_ID:
        raise SyncError("meta_business_identity_mismatch")
    accounts = {}
    edges = {}
    for edge in ("owned_ad_accounts", "client_ad_accounts"):
        after = None
        seen_cursors = set()
        edge_ids = set()
        pages = 0
        while True:
            params = {"fields": "id,account_id,name,account_status", "limit": 500}
            if after:
                params["after"] = after
            payload = get(token, BM_ID + "/" + edge, params)
            rows = payload.get("data")
            if not isinstance(rows, list):
                raise SyncError("meta_account_list_missing")
            pages += 1
            for row in rows:
                account_id = str(row.get("account_id", ""))
                name = row.get("name")
                status = row.get("account_status")
                if (not re.fullmatch(r"[0-9]{1,32}", account_id)
                        or row.get("id") != "act_" + account_id
                        or not isinstance(name, str) or len(name) > 255
                        or type(status) is not int):
                    raise SyncError("meta_account_row_invalid")
                accounts[account_id] = (account_id, name, BM_ID, status)
                edge_ids.add(account_id)
            paging = payload.get("paging") or {}
            if not paging.get("next"):
                break
            # Reconstruct a fixed-host request from the opaque cursor; never follow
            # Meta's next URL, which can contain a token.
            after = (paging.get("cursors") or {}).get("after")
            if not isinstance(after, str) or not after or after in seen_cursors:
                raise SyncError("meta_pagination_incomplete")
            seen_cursors.add(after)
        edges[edge] = {"count": len(edge_ids), "pages": pages}
    return sorted(accounts.values()), {"bm_id": BM_ID, "bm_name": business.get("name"), "edges": edges}


def writer(config):
    import pymysql
    connection = pymysql.connect(host=HOST, port=WRITE_PORT,
        user=config["ADMIN_MAPPING_MYSQL_USER"], password=config["ADMIN_MAPPING_MYSQL_PASSWORD"],
        database="ads_ai", charset="utf8mb4", connect_timeout=3, read_timeout=15,
        write_timeout=15, autocommit=False)
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT DATABASE(),@@read_only")
            if cursor.fetchone() != ("ads_ai", 0):
                raise SyncError("ads_ai_writer_identity_mismatch")
            cursor.execute("SET SESSION time_zone='+00:00'")
            cursor.execute("SET SESSION innodb_lock_wait_timeout=10")
    except Exception:
        connection.close()
        raise
    return connection


def create_table(config):
    # Deployment-only operation. The scheduled run has no CREATE/ALTER/DROP path.
    connection = writer(config)
    try:
        with connection.cursor() as cursor:
            cursor.execute(Path(__file__).with_name("schema.sql").read_text(encoding="utf-8"))
        connection.commit()
    finally:
        connection.close()


def write_snapshot(config, accounts, stamp):
    connection = writer(config)
    try:
        connection.begin()
        with connection.cursor() as cursor:
            sql = "INSERT INTO " + TABLE + " (account_id,account_name,bm_id,account_status,created_at,updated_at) " \
                  "VALUES (%s,%s,%s,%s,%s,%s) ON DUPLICATE KEY UPDATE " \
                  "account_name=VALUES(account_name),account_status=VALUES(account_status),updated_at=VALUES(updated_at)"
            for start in range(0, len(accounts), 200):
                cursor.executemany(sql, [row + (stamp, stamp) for row in accounts[start:start + 200]])
            cursor.execute("DELETE FROM " + TABLE + " WHERE bm_id=%s AND updated_at<>%s", (BM_ID, stamp))
            removed = cursor.rowcount
        connection.commit()
        return removed
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def digest(accounts):
    value = json.dumps(sorted(accounts), ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(value).hexdigest()


def verify_snapshot(config, accounts, stamp):
    # A commit with a lost response is never blindly replayed. This check is also
    # suitable for diagnosing it later, on the read-only replica.
    query = "SELECT JSON_OBJECT('account_id',account_id,'account_name',account_name,'bm_id',bm_id," \
            "'account_status',account_status,'created_at',DATE_FORMAT(created_at,'%Y-%m-%d %H:%i:%s.%f')," \
            "'updated_at',DATE_FORMAT(updated_at,'%Y-%m-%d %H:%i:%s.%f')) FROM " + TABLE + \
            " WHERE bm_id='" + BM_ID + "' ORDER BY account_id;"
    for attempt in range(3):
        rows = read_rows(config, query)
        actual = [(r["account_id"], r["account_name"], r["bm_id"], r["account_status"]) for r in rows]
        if (actual == accounts and all(r["updated_at"] == stamp and r["created_at"] <= stamp for r in rows)):
            return {"replica_verified": True, "row_count": len(rows), "sha256": digest(actual)}
        if attempt < 2:
            time.sleep(3)
    raise SyncError("committed_snapshot_replica_mismatch")


def save_receipt(path, value):
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temp.replace(path)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=("preview", "create-table", "sync"))
    parser.add_argument("--env-file", default=ENV_FILE)
    parser.add_argument("--state-dir", default=STATE_DIR)
    args = parser.parse_args()
    state = Path(args.state_dir)
    state.mkdir(parents=True, exist_ok=True)
    with (state / "sync.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print(json.dumps({"status": "skipped", "reason": "sync_already_running"}))
            return 0
        receipt = {"started_at_utc": datetime.now(timezone.utc).isoformat(), "mode": args.mode, "table": TABLE}
        try:
            config = settings(args.env_file)
            if args.mode == "create-table":
                create_table(config)
                receipt.update(status="success", operation="create_table")
            else:
                accounts, metadata = collect_accounts(load_token(config))
                receipt.update(metadata, row_count=len(accounts), sha256=digest(accounts))
                stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f")
                if args.mode == "sync":
                    receipt["synced_at_utc"] = stamp
                    receipt["removed_rows"] = write_snapshot(config, accounts, stamp)
                    receipt["committed"] = True
                    receipt.update(verify_snapshot(config, accounts, stamp))
                receipt["status"] = "success"
            receipt["finished_at_utc"] = datetime.now(timezone.utc).isoformat()
            save_receipt(state / (args.mode + "-latest.json"), receipt)
            if args.mode == "sync":
                save_receipt(state / "last-success.json", receipt)
            print(json.dumps(receipt, ensure_ascii=False))
            return 0
        except Exception as exc:
            # Driver and HTTP exception text may contain credentials/queries.
            receipt.update(status="failed", error=str(exc) if isinstance(exc, SyncError) else type(exc).__name__,
                           finished_at_utc=datetime.now(timezone.utc).isoformat())
            save_receipt(state / (args.mode + "-latest.json"), receipt)
            print(json.dumps(receipt, ensure_ascii=False))
            return 1


if __name__ == "__main__":
    raise SystemExit(main())
