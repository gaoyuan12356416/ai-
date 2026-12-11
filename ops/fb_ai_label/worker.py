"""Apply Facebook Page post disclosure to confirmed native publications only."""
import argparse
import json
import os
import re
import sqlite3
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlencode

import requests

ROOT = Path("/mnt/data-disk/fb-ai-label")
SOURCE = Path("/mnt/data-disk/fb-auto-post-publisher/fb-auto-post.sqlite3")
SETTINGS = Path("/mnt/data-disk/story-copy/captions.sqlite3")
OBSERVATIONS = Path("/mnt/data-disk/social-material-effects/facebook-observations.sqlite3")
BASE = "https://graph.facebook.com/v27.0/"
AUTO = """
SELECT t.page_id,t.graph_post_id video,t.completed_at_utc published,'' owner,
 (SELECT a.credential_id FROM fb_auto_publish_attempt a WHERE a.task_id=t.id
  AND a.result_kind='accepted' ORDER BY a.sequence DESC LIMIT 1) preferred
FROM fb_auto_publish_ledger l CROSS JOIN fb_auto_task t ON t.id=l.task_id
WHERE l.updated_at_utc>=? AND l.updated_at_utc<=? AND l.status='published' AND l.unknown_outcome=0
AND t.status='published' AND t.graph_post_id=l.graph_post_id AND t.page_id=l.page_id
AND t.unknown_outcome=0"""
MANUAL = """
SELECT t.page_id,t.graph_post_id video,t.updated_at_utc published,
 CASE COALESCE(json_extract(snapshot_json,'$.credential_mode'),'page_pool')
 WHEN 'page_pool' THEN '' WHEN 'operator' THEN
 CASE WHEN json_extract(snapshot_json,'$.credential_owner_id')=json_extract(snapshot_json,'$.actor.sub_user_id')
 THEN json_extract(snapshot_json,'$.credential_owner_id') ELSE 'invalid' END ELSE 'invalid' END owner,
 (SELECT a.credential_id FROM fb_video_attempt a WHERE a.task_id=t.task_id AND a.graph_post_id=t.graph_post_id
 AND a.credential_id<>'' ORDER BY a.id LIMIT 1) preferred
FROM fb_video_task t WHERE t.status='published' AND t.unknown_outcome=0 AND t.updated_at_utc>=? AND t.updated_at_utc<=?"""
SCHEMA = """
CREATE TABLE IF NOT EXISTS config(name TEXT PRIMARY KEY,value INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS labels(page TEXT, video TEXT, published INTEGER NOT NULL, owner TEXT,
 preferred TEXT, historical INTEGER NOT NULL, native TEXT DEFAULT '',state TEXT NOT NULL DEFAULT 'pending',
 rejected TEXT NOT NULL DEFAULT '[]', attempts INTEGER NOT NULL DEFAULT 0, due INTEGER NOT NULL DEFAULT 0,
 reason TEXT NOT NULL DEFAULT '', receipt_at INTEGER, PRIMARY KEY(page,video));
CREATE INDEX IF NOT EXISTS labels_due ON labels(state,due);
"""


def stamp(seconds):
    return datetime.fromtimestamp(seconds, timezone.utc).isoformat(timespec="seconds")


def readonly(path):
    db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=8)
    db.row_factory = sqlite3.Row
    return db


def config(db, key):
    row = db.execute("SELECT value FROM config WHERE name=?", (key,)).fetchone()
    return row[0] if row else None


def discover(db, now):
    end = config(db, "history_end")
    if end is None:
        raise RuntimeError("initialize the explicit history window first")
    start = end - 86400
    lower = max(start, (config(db, "scan_to") or start) - 120)
    with closing(readonly(SETTINGS)) as prefs:
        history = list(prefs.execute("SELECT at,enabled FROM switches WHERE endpoint='fb_ai_label' ORDER BY at DESC,id DESC"))
    with closing(readonly(SOURCE)) as src, db:
        src.execute("BEGIN")
        for query in (AUTO, MANUAL):
            for r in src.execute(query, (stamp(lower), stamp(now))):
                if not r["published"]:
                    continue
                published = int(datetime.fromisoformat(r["published"]).timestamp())
                if published < start or published > now:
                    continue
                enabled = next((v for at, v in history if at <= published), True)
                page, video = str(r["page_id"]), str(r["video"])
                if not page.isdigit() or not (video.isdigit() or re.fullmatch(page + r"_\d+", video)):
                    raise ValueError("invalid confirmed publication identity")
                state = "pending" if published <= end or enabled else "off"
                db.execute("""INSERT OR IGNORE INTO labels(page,video,published,owner,preferred,historical,state)
                        VALUES(?,?,?,?,?,?,?)""", (page, video, published, r["owner"], r["preferred"],
                                                  int(published <= end), state))
        db.execute("INSERT OR REPLACE INTO config VALUES('scan_to',?)", (now,))


def credentials(rows):
    """Read only current eligible authorizations, using the CPU SQL connection gate."""
    pages = {r["page"] for r in rows}
    if not all(re.fullmatch(r"[1-9]\d+", p) for p in pages):
        raise ValueError("invalid page")
    ids = ",".join("'" + p + "'" for p in sorted(pages))
    owner_field, join = "''", ""
    if any(r["owner"] for r in rows):
        owner_field = "COALESCE(f.user_id,'')"
        join = "LEFT JOIN ads_facebook_info f ON CAST(f.facebookUserID AS BINARY)=CAST(p.fb_user_id AS BINARY)"
    sql = f"""SELECT @@read_only;
    SELECT p.page_id,p.id,{owner_field},p.page_access_token
    FROM ads_facebook_page_post p {join}
    WHERE p.page_id IN ({ids}) AND p.status<>1 AND TRIM(p.page_access_token)<>''
    AND TRIM(p.fb_user_id)<>'' ORDER BY p.page_id,p.id;"""
    e = os.environ
    if e["FB_AUTO_MYSQL_PORT"] != "63350":
        raise ValueError("invalid read endpoint")
    result = subprocess.run(["/usr/bin/mysql", "--batch", "--skip-column-names", "--raw",
                             "--connect-timeout=4", "-h", e["FB_AUTO_MYSQL_HOST"], "-P", "63350",
                             "-u", e["FB_AUTO_MYSQL_USER"], e["FB_AUTO_MYSQL_DATABASE"]],
                            input=sql, text=True, capture_output=True, timeout=65,
                            env={**e, "MYSQL_PWD": e["FB_AUTO_MYSQL_PASSWORD"]})
    lines = result.stdout.splitlines()
    if result.returncode or not lines or lines[0] != "1":
        raise RuntimeError("credential directory unavailable")
    groups = {}
    for line in lines[1:]:
        page, key, owner, token = line.split("\t")
        groups.setdefault(page, []).append((key, owner, token))
    return groups


def graph_batch(ops):
    """Send scoped subrequests and correlate each individual Meta acknowledgement."""
    entries = []
    for method, target, data, token in ops:
        entry = dict(method=method, relative_url="v27.0/" + target + "?" + urlencode({"access_token": token}))
        if method == "GET":
            entry["relative_url"] += "&" + urlencode(data)
        else:
            entry["body"] = urlencode(data)
        entries.append(entry)
    with requests.Session() as client:
        client.trust_env = False
        response = client.post(BASE, data={"access_token": ops[0][3], "batch": json.dumps(entries),
                                          "include_headers": "false"}, timeout=(6, 65), allow_redirects=False)
        value = response.json()
    if not isinstance(value, list) or len(value) != len(ops):
        error = value.get("error", {}) if isinstance(value, dict) else {}
        # No per-item result. A header/outer credential is not evidence about the other Pages.
        if str(error.get("code")) in {"10", "190", "200"}:
            if len(ops) == 1:
                return [(response.status_code, value)]
            middle = len(ops) // 2
            return graph_batch(ops[:middle]) + graph_batch(ops[middle:])
        raise RuntimeError("batch_error_" + str(error.get("code", response.status_code)))
    result = []
    for entry in value:
        try:
            body = json.loads(entry["body"])
            result.append((entry["code"], body if isinstance(body, dict) else {}))
        except (KeyError, TypeError, ValueError):
            result.append((503, {}))
    return result


def save_error(db, row, stage, status, body, credential):
    e = body.get("error") or {}
    code, sub = str(e.get("code", status)), str(e.get("error_subcode", ""))
    rejected = json.loads(row["rejected"])
    if code in {"10", "100", "190", "200", "803"} and status < 500 and not e.get("is_transient"):
        rejected.append(credential)
        delay = 0
    else:
        delay = min(3600, 30 * 2 ** min(row["attempts"], 7))
    db.execute("UPDATE labels SET due=?,reason=?,rejected=?,attempts=attempts+1 WHERE page=? AND video=?",
               (int(time.time()) + delay, f"{stage}:{code}:{sub}", json.dumps(rejected), row["page"], row["video"]))


def known_posts(rows):
    """Reuse the native Page post ID already correlated to this video by the metrics collector."""
    keys = {r["page"] + "_" + r["video"]:r["page"] for r in rows if r["video"].isdigit() and not r["native"]}
    if not keys or not OBSERVATIONS.is_file():
        return {}
    try:
        with closing(readonly(OBSERVATIONS)) as db:
            placeholders = ",".join("?" for _ in keys)
            records = db.execute("SELECT id,native FROM observation WHERE id IN (" + placeholders + ")", tuple(keys))
            return {key:native for key, native in records if re.fullmatch(keys[key] + r"_\d+", native or "")}
    except sqlite3.Error:
        return {}


def timeline_post(row, body):
    matches = set()
    for post in body.get("data", []):
        native = str(post.get("id", ""))
        if not re.fullmatch(row["page"] + r"_\d+", native):
            continue
        for media in post.get("attachments", {}).get("data", []):
            if media.get("media_type") == "video" and str((media.get("target") or {}).get("id")) == row["video"]:
                matches.add(native)
    return matches.pop() if len(matches) == 1 else ""


def process(db, rows, directory):
    known = known_posts(rows)
    selected = []
    for row in rows:
        cached = known.get(row["page"] + "_" + row["video"])
        if cached and row["reason"].startswith("resolve:"):
            row = dict(row, native=cached, rejected="[]", reason="")
            db.execute("UPDATE labels SET native=?,rejected='[]',reason='' WHERE page=? AND video=?",
                       (cached, row["page"], row["video"]))
        owner = row["owner"]
        scopes = [c for c in directory.get(row["page"], []) if owner == "" or (owner and owner.isdigit() and owner == c[1])]
        scopes.sort(key=lambda c: c[0] != row["preferred"])
        rejected = set(json.loads(row["rejected"]))
        invalid_tokens = {token for key, _, token in scopes if key in rejected}
        cred = next((c for c in scopes if c[0] not in rejected and c[2] not in invalid_tokens), None)
        if not cred:
            reason = row["reason"] if scopes and rejected else "no_eligible_authorization"
            db.execute("UPDATE labels SET state='unavailable',reason=? WHERE page=? AND video=?",
                       (reason, row["page"], row["video"]))
            continue
        selected.append((row, cred))
    db.commit()
    writes = []
    reads = []
    for row, cred in selected:
        native = row["native"] or known.get(row["page"] + "_" + row["video"]) or (row["video"] if "_" in row["video"] else "")
        if native:
            writes.append((row, cred, native))
        else:
            reads.append((row, cred))
    if reads:
        data = graph_batch([("GET", r["video"], {"fields":"id,post_id"}, c[2]) for r, c in reads])
        missing = []
        for (r, c), (status, body) in zip(reads, data):
            native = str(body.get("post_id") or "")
            if native.isdigit():
                native = r["page"] + "_" + native
            if status == 200 and body.get("id") == r["video"] and re.fullmatch(r["page"] + r"_\d+", native):
                writes.append((r, c, native))
                db.execute("UPDATE labels SET native=? WHERE page=? AND video=?", (native, r["page"], r["video"]))
            elif (status == 200 and body.get("id") == r["video"] and not native) or (body.get("error") or {}).get("error_subcode") == 33:
                missing.append((r, c))
            else:
                save_error(db, r, "resolve", status if status != 200 else 100, body, c[0])
        db.commit()
        if missing:
            data = graph_batch([("GET", r["page"] + "/published_posts", {
                "fields":"id,attachments{target,media_type}", "since":r["published"]-7200,
                "until":r["published"]+3600, "limit":100}, c[2]) for r, c in missing])
            for (r, c), (status, body) in zip(missing, data):
                native = timeline_post(r, body) if status == 200 else ""
                if native:
                    writes.append((r, c, native))
                    db.execute("UPDATE labels SET native=? WHERE page=? AND video=?", (native, r["page"], r["video"]))
                else:
                    save_error(db, r, "page_lookup", status if status != 200 else 100, body, c[0])
    db.commit()
    if writes:
        data = graph_batch([("POST", n, {"is_ai_generated":"true"}, c[2]) for _, c, n in writes])
        for (r, c, native), (status, body) in zip(writes, data):
            if status == 200 and body.get("success") is True:
                db.execute("""UPDATE labels SET state='accepted',native=?,receipt_at=?,reason='',attempts=attempts+1
                            WHERE page=? AND video=?""", (native, int(time.time()), r["page"], r["video"]))
            else:
                save_error(db, r, "update", status, body, c[0])
    db.commit()


def defer(db, rows, exc):
    db.rollback()
    reason = str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__
    print("retry", reason, flush=True)
    with db:
        db.executemany("""UPDATE labels SET due=?,reason=?,attempts=attempts+1
                          WHERE page=? AND video=? AND state='pending'""",
                       [(int(time.time()) + min(900, 30 * 2 ** min(r["attempts"], 5)),
                         reason, r["page"], r["video"]) for r in rows])


def process_group(group, directory):
    with closing(sqlite3.connect(ROOT / "labels.sqlite3", timeout=20)) as db:
        try:
            process(db, group, directory)
        except (requests.RequestException, ValueError, RuntimeError) as exc:
            defer(db, group, exc)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--init-end", type=int)
    args = parser.parse_args()
    with closing(sqlite3.connect(ROOT / "labels.sqlite3", timeout=10)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA journal_mode=WAL")
        db.executescript(SCHEMA)
        if args.init_end:
            with db:
                db.execute("INSERT OR IGNORE INTO config VALUES('history_end',?)", (args.init_end,))
            if config(db, "history_end") != args.init_end:
                raise ValueError("existing window differs")
            discover(db, int(time.time()))
            return
        while True:
            now = int(time.time())
            if now - (config(db, "scan_to") or 0) >= 60:
                discover(db, now)
            rows = list(db.execute("""SELECT * FROM labels WHERE state='pending' AND due<=?
                                      ORDER BY historical, due, rowid LIMIT 240""", (now,)))
            if not rows:
                time.sleep(5)
                continue
            try:
                directory = credentials(rows)
            except (ValueError, RuntimeError, subprocess.TimeoutExpired) as exc:
                defer(db, rows, exc)
                time.sleep(3)
                continue
            with ThreadPoolExecutor(max_workers=6) as pool:
                futures = [pool.submit(process_group, rows[i:i+40], directory) for i in range(0, len(rows), 40)]
                for job in futures:
                    job.result()


if __name__ == "__main__":
    main()
