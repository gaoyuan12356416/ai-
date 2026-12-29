"""Read one Feishu tab and publish its nonblank rows as a single MySQL snapshot."""
import argparse
import datetime as dt
import json
import sys
from pathlib import Path

import pymysql
import requests

CONFIG = Path("/etc/tt-native-series-map.json")
SHEET = "0vWjTq"
API = "https://open.feishu.cn/open-apis"
TABLE = "ads_ai.tiktok_native_series_mapping"
HEADERS = ("内部资源id", "内部剧Series_key", "内部剧名", "TikTok号", "TT剧ID",
           "TT剧名", "语种", "tt账号", "上传日期", "状态", "备注")
FIELDS = ("internal_resource_id", "series_key", "internal_title", "tiktok_handle",
          "tt_series_id", "tt_title", "language", "tt_account", "upload_date", "status", "remark")
COLUMNS = ("sheet_row",) + FIELDS + ("raw_values", "source_revision", "is_active", "synced_at")
UPSERT = ("INSERT INTO " + TABLE + " (" + ",".join(COLUMNS) + ") VALUES ("
          + ",".join(["%s"] * len(COLUMNS)) + ") ON DUPLICATE KEY UPDATE "
          + ",".join(c + "=VALUES(" + c + ")" for c in COLUMNS[1:]))
RETIRE = "UPDATE " + TABLE + " SET is_active=0 WHERE is_active=1 AND synced_at < %s"
BEIJING = dt.timezone(dt.timedelta(hours=8))


class SyncError(Exception):
    """Only fixed diagnostic messages and numeric error codes may enter the journal."""


def result(response):
    response.raise_for_status()
    obj = response.json()
    if obj.get("code") != 0:
        raise SyncError("Feishu code %s" % int(obj.get("code", -1)))
    return obj


def read_sheet(cfg):
    with requests.Session() as session:
        auth = result(session.post(API + "/auth/v3/tenant_access_token/internal",
                                   json={"app_id": cfg["app_id"], "app_secret": cfg["app_secret"]},
                                   timeout=(5, 15), allow_redirects=False))
        session.headers.update({"Authorization": "Bearer " + auth["tenant_access_token"]})
        base = API + "/sheets/v2/spreadsheets/" + cfg["spreadsheet"]

        def get(path, **params):
            return result(session.get(base + path, params=params, timeout=(5, 25),
                                      allow_redirects=False))["data"]

        return read_pages(get)


def read_pages(get):
    meta = get("/metainfo")
    sheet = next((s for s in meta["sheets"] if s["sheetId"] == SHEET), None)
    if not sheet or sheet["columnCount"] < len(HEADERS) or sheet["rowCount"] < 1:
        raise SyncError("missing source tab or columns")
    rev = int(meta["properties"]["revision"])
    rows = []
    for first in range(1, sheet["rowCount"] + 1, 500):
        last = min(first + 499, sheet["rowCount"])
        area = f"{SHEET}!A{first}:K{last}"
        data = get("/values/" + area, valueRenderOption="ToString",
                   dateTimeRenderOption="FormattedString")
        page = data["valueRange"]
        if int(data["revision"]) != rev or int(page["revision"]) != rev:
            raise SyncError("sheet changed during read")
        if page["range"] != area or len(page["values"]) != last - first + 1:
            raise SyncError("incomplete source range")
        for n, cells in enumerate(page["values"], first):
            if not isinstance(cells, list) or len(cells) != len(HEADERS):
                raise SyncError(f"incomplete source row {n}")
            if n == 1:
                if tuple(str(c).strip() for c in cells) != HEADERS:
                    raise SyncError("source headers changed")
            elif any(c is not None and str(c).strip() for c in cells):
                rows.append((n, cells))
    return rev, rows


def parse_date(value):
    if not value:
        return None
    value = value.strip()
    try:
        if value.isascii() and value.isdigit() and len(value) == 5:
            return dt.date(1899, 12, 30) + dt.timedelta(days=int(value))
        return dt.datetime.strptime(value.replace("/", "-"), "%Y-%m-%d").date()
    except ValueError:
        return None


def prepare(rev, rows, now):
    records = []
    warnings = []
    for n, cells in rows:
        values = [None if cell is None or cell == "" else str(cell) for cell in cells]
        if values[4]:
            values[4] = values[4].strip() or None
        values[8] = parse_date(values[8])
        if cells[8] and not values[8]:
            warnings.append(f"I{n}")
        for idx in (0, 1, 3, 4, 6, 7, 9):
            if values[idx] and len(values[idx]) > (64 if idx == 6 else 191):
                warnings.append(f"{chr(65 + idx)}{n}")
                values[idx] = None  # The full cell remains available in raw_values.
        raw = json.dumps(cells, ensure_ascii=False, separators=(",", ":"))
        records.append((n, *values, raw, rev, 1, now))
    return records, warnings


def writer(cfg):
    return pymysql.connect(host="101.32.56.53", port=63353, database="ads_ai",
                           user=cfg["db_user"], password=cfg["db_password"],
                           charset="utf8mb4", connect_timeout=3, read_timeout=5,
                           write_timeout=5, autocommit=False)


def check_writer(cur):
    cur.execute("SELECT DATABASE(), @@read_only")
    if cur.fetchone() != ("ads_ai", 0):
        raise SyncError("unexpected database or read-only writer")


def publish(conn, records, now):
    try:
        with conn.cursor() as cur:
            check_writer(cur)
            if records:
                cur.executemany(UPSERT, records)
            retired = cur.execute(RETIRE, (now,))
        conn.commit()
        return retired
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true", help="apply the snapshot, default is read only")
    args = parser.parse_args()
    cfg = json.loads(CONFIG.read_text(encoding="utf-8"))
    rev, rows = read_sheet(cfg)
    now = dt.datetime.now(BEIJING).replace(tzinfo=None)
    records, warnings = prepare(rev, rows, now)
    retired = publish(writer(cfg), records, now) if args.apply else None
    print(json.dumps({"mode": "applied" if args.apply else "preview", "revision": rev,
                      "rows": len(records), "retired": retired, "synced_at": now.isoformat(),
                      "raw_only_count": len(warnings), "raw_only_cells": warnings[:20]}))


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        reason = str(exc) if isinstance(exc, SyncError) else type(exc).__name__
        if isinstance(exc, pymysql.MySQLError) and exc.args and isinstance(exc.args[0], int):
            reason += " %d" % exc.args[0]
        print("native series sync failed: " + reason, file=sys.stderr)
        sys.exit(1)
