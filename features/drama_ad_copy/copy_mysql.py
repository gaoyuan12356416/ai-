"""Dedicated ads_ai publisher. Only the explicit deployment CLI runs DDL."""

from __future__ import annotations

import re
import sys
from contextlib import contextmanager
from pathlib import Path

from .catalog import ENV
from .library import PLATFORMS, valid_id

SCHEMA = Path(__file__).resolve().parents[2] / "ops/drama-ad-copy/schema.sql"


@contextmanager
def writer():
    import pymysql

    credentials = {}
    for line in ENV.read_text(encoding="utf-8").splitlines():
        key, sep, value = line.partition("=")
        if sep and key in ("ADMIN_MAPPING_MYSQL_USER", "ADMIN_MAPPING_MYSQL_PASSWORD"):
            credentials[key] = value.strip().strip('"').strip("'")
    if len(credentials) != 2 or not all(credentials.values()):
        raise RuntimeError("copy_writer_credentials_missing")
    conn = pymysql.connect(
        host="101.32.56.53",
        port=63353,
        database="ads_ai",
        user=credentials["ADMIN_MAPPING_MYSQL_USER"],
        password=credentials["ADMIN_MAPPING_MYSQL_PASSWORD"],
        charset="utf8mb4",
        init_command="SET SESSION time_zone='+08:00'",
        connect_timeout=5,
        read_timeout=20,
        write_timeout=20,
        autocommit=False,
    )
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT DATABASE(),@@read_only")
            if cur.fetchone() != ("ads_ai", 0):
                raise RuntimeError("copy_writer_endpoint_mismatch")
        yield conn
    finally:
        conn.close()


def create_table():
    sql = SCHEMA.read_text(encoding="utf-8").strip()
    if (
        not re.fullmatch(
            r"CREATE TABLE IF NOT EXISTS `ads_ai`\.`drama_ad_copy`\s*\([^;]+\)"
            r"\s+ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci"
            r"(?: COMMENT='[^';\r\n]+')?;",
            sql,
        )
        or "/*" in sql
    ):
        raise ValueError("invalid_copy_schema")
    with writer() as conn, conn.cursor() as cur:
        cur.execute(sql)


# MySQL evaluates assignments left-to-right. Compare the old copy_id before
# assigning the new one, so same-ID replays preserve edits to the stored copy.
_UPSERT = """INSERT INTO ads_ai.drama_ad_copy
    (product_id,content_id,platform,slot_no,copy_id,source,title,body)
    VALUES (%s,%s,%s,%s,%s,%s,%s,%s)
    ON DUPLICATE KEY UPDATE
    title=IF(copy_id <=> VALUES(copy_id),title,VALUES(title)),
    body=IF(copy_id <=> VALUES(copy_id),body,VALUES(body)),
    source=IF(copy_id <=> VALUES(copy_id),source,VALUES(source)),
    copy_id=VALUES(copy_id),in_pool=1"""

_RETIRE = """UPDATE ads_ai.drama_ad_copy SET in_pool=0
    WHERE product_id=%s AND content_id=%s AND platform=%s
    AND slot_no IS NOT NULL AND slot_no>%s AND in_pool<>0"""


class RolledBack(RuntimeError):
    """The transaction failed before COMMIT and the server acknowledged rollback."""


class InvalidPool(ValueError):
    """Rejected before a transaction was attempted."""


def publish(conn, cid, platform, pairs):
    """Reconcile one complete generated pool atomically. NULL slots belong to external authors."""
    if not valid_id(cid) or platform not in PLATFORMS or not isinstance(pairs, list) or len(pairs) > 500:
        raise InvalidPool("invalid_copy_pool")
    scope = (1479, cid, platform)
    rows = []
    for slot, pair in enumerate(pairs, 1):
        copy_id, source, title, body = (pair.get(k) for k in ("copy_id", "source", "title", "body"))
        if not (copy_id and source and title and body):
            raise InvalidPool("invalid_copy_pair")
        rows.append((*scope, slot, copy_id, source, title, body))
    try:
        conn.begin()
        with conn.cursor() as cur:
            for offset in range(0, len(rows), 100):
                cur.executemany(_UPSERT, rows[offset : offset + 100])
            cur.execute(_RETIRE, (*scope, len(rows)))
    except BaseException as failure:
        try:
            conn.rollback()
        except Exception as rollback_failure:
            raise failure from rollback_failure
        if isinstance(failure, Exception):
            raise RolledBack(type(failure).__name__) from failure
        raise
    # Once COMMIT is sent a lost reply cannot be disambiguated by rolling back.
    conn.commit()


if __name__ == "__main__":
    if sys.argv[1:] != ["create"]:
        raise SystemExit("Usage: python -m features.drama_ad_copy.copy_mysql create")
    try:
        create_table()
    except Exception as exc:
        raise SystemExit("copy_schema_failed " + type(exc).__name__) from None
