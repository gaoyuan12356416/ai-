"""A single SQLite owner, reachable only by local editing and publishing workers."""
import contextlib
import json
import os
from pathlib import Path
import re
import socket
import socketserver
import sqlite3
import struct
import subprocess
import time

from material_duration import SOCKET, number

DB = Path("/mnt/data-disk/social-material-duration/measurements.sqlite3")
SCHEMA = """
CREATE TABLE IF NOT EXISTS material_duration (
    material_id TEXT NOT NULL,
    url_sha256 TEXT NOT NULL CHECK(length(url_sha256) = 64),
    seconds REAL NOT NULL CHECK(seconds > 0 AND seconds <= 86400),
    source TEXT NOT NULL CHECK(source IN ('edit_qa','x_probe','fb_probe')),
    media_sha256 TEXT NOT NULL DEFAULT '',
    receipt_id TEXT NOT NULL DEFAULT '',
    measured_at INTEGER NOT NULL,
    PRIMARY KEY(material_id, url_sha256)
) WITHOUT ROWID;
"""
MAX_PROBE_AGE = 86400 * 7


def check(k):
    if (not isinstance(k, (tuple, list)) or len(k) != 2 or not all(isinstance(s, str) for s in k)
            or not re.fullmatch("[1-9][0-9]{0,30}", k[0]) or not re.fullmatch("[0-9a-f]{64}", k[1])):
        raise ValueError("invalid key")
    return tuple(k)


def read(db, identity, clock):
    row = db.execute("SELECT seconds,media_sha256,receipt_id,source,measured_at FROM material_duration "
                     "WHERE material_id=? AND url_sha256=?", check(identity)).fetchone()
    if not row or (row[3] != 'edit_qa' and clock - row[4] > MAX_PROBE_AGE):
        return {}
    return dict(seconds=row[0], sha=row[1], receipt=row[2], source=row[3])


def serve(db, user, msg, clock):
    if user not in ("root", "fb-auto-post", "x-post-daily", "x-post-automation"):
        raise PermissionError
    action = msg["action"]
    if action == "many":
        keys = msg["keys"]
        if not isinstance(keys, list) or len(keys) > 200:
            raise ValueError("request limit")
        return dict(values=[read(db, k, clock).get("seconds") for k in keys])
    k = check(msg["key"])
    if action == "lookup":
        return read(db, k, clock)
    if action != "save":
        raise ValueError("invalid method")
    value = number(msg["seconds"])
    if not value or value > 86400:
        raise ValueError("invalid measurement")
    sha, receipt = msg["sha"], msg["receipt"]
    if sha or receipt:
        if (user != "root" or not re.fullmatch("[0-9a-f]{64}", sha)
                or not re.fullmatch("[1-9][0-9]{0,30}", receipt)):
            raise PermissionError
        origin = "edit_qa"
    else:
        if sha != "" or receipt != "" or user == "root":
            raise PermissionError
        origin = "fb_probe" if user == "fb-auto-post" else "x_probe"
    with db:
        prior = read(db, k, clock)
        if prior.get("source") == "edit_qa":
            return dict(saved=(sha == prior["sha"] and receipt == prior["receipt"]
                               and abs(prior["seconds"] - value) < 0.001))
        db.execute("""INSERT INTO material_duration
                (material_id,url_sha256,seconds,source,media_sha256,receipt_id,measured_at)
                VALUES (?,?,?,?,?,?,?) ON CONFLICT(material_id,url_sha256)
                DO UPDATE SET seconds=excluded.seconds,source=excluded.source,
                   media_sha256=excluded.media_sha256,receipt_id=excluded.receipt_id,
                   measured_at=excluded.measured_at""", (*k, value, origin, sha, receipt, clock))
    return {"saved": True}


class Handler(socketserver.StreamRequestHandler):
    def handle(self):
        import pwd
        self.connection.settimeout(1)
        try:
            _, uid, _ = struct.unpack("3i", self.connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
            user = pwd.getpwuid(uid).pw_name
            raw = self.rfile.readline(32769)
            if len(raw) > 32768:
                return
            ans = serve(self.server.db, user, json.loads(raw), int(time.time()))
        except (ValueError, TypeError, OSError, KeyError, sqlite3.Error, RecursionError):
            ans = {}
        with contextlib.suppress(OSError):
            self.wfile.write(json.dumps(ans, allow_nan=False).encode("ascii")+b"\n")


def main():
    os.umask(0o077)
    with contextlib.closing(sqlite3.connect(DB, timeout=1)) as db:
        db.execute("PRAGMA synchronous=FULL")
        db.executescript(SCHEMA)
        p = Path(SOCKET)
        if p.is_socket():
            p.unlink()
        socketserver.UnixStreamServer.request_queue_size = 96
        with socketserver.UnixStreamServer(SOCKET, Handler) as server:
            server.db = db
            # SO_PEERCRED is authoritative; the service has no TCP sockets.
            subprocess.run(["/usr/bin/setfacl", "-m", "u:fb-auto-post:rw,u:x-post-daily:rw,u:x-post-automation:rw", SOCKET], check=True)
            server.serve_forever()


if __name__ == "__main__":
    main()
