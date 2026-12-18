"""One complete Beijing-day MoboReels recommendation snapshot for both publishers."""
import argparse
from contextlib import closing
from datetime import datetime
import http.client
import json
import os
from pathlib import Path
import subprocess
import sys

from channel import BJ, ROOT, TEMPLATES, day_now, ledger, operator, require, safe_error


def recommendations(day, page):
    """Same filters, paging boundary and first-occurrence order as Copy Resource IDs."""
    stories, resources, missing = set(), {}, []
    number, total, fetched = 1, None, None
    while True:
        data = page(dict(project_type="2", query_date=day, page_index=str(number),
                         page_size="100", refresh="1" if number == 1 else "0"))
        if total is None:
            total, fetched = data["total"], data["fetched_at"]
            require(type(total) is int and 0 <= total <= 20000 and fetched, "invalid_snapshot")
            stamp = datetime.fromisoformat(fetched.replace("Z", "+00:00"))
            require(stamp.tzinfo and stamp.astimezone(BJ).date().isoformat() == day,
                    "stale_snapshot")
        rows = data["list"]
        require(data["query_date"] == day and data["project_type"] == 2
                and data["total"] == total and data["source_total"] == total
                and data["page_index"] == number and data["fetched_at"] == fetched
                and isinstance(rows, list) and len(rows) == min(100, total - len(stories)),
                "inconsistent_snapshot")
        require(not data.get("resource_mapping_error"), "resource_mapping_unavailable")
        for row in rows:
            sid = row["story_id"]
            require(isinstance(sid, str) and sid.strip() and sid not in stories, "invalid_story")
            stories.add(sid)
            code = row.get("resource_id")
            if isinstance(code, str) and code.strip():
                resources.setdefault(code.strip(), None)
            else:
                missing.append(sid)
        if len(stories) == total:
            return dict(day=day, fetched_at=fetched, total=total, ids=list(resources), missing=missing)
        number += 1


def fetch(day):
    from features.moboreels_library.settings import read_env_file
    actor = operator("moboreelsRecommendations")
    token = read_env_file("/etc/moboreels-library.env")["MOBOREELS_INTERNAL_TOKEN"]

    def page(query):
        envelope = dict(method="GET", path="/recommendations", body={}, query=query, actor=actor)
        with closing(http.client.HTTPConnection("127.0.0.1", 8864, timeout=180)) as conn:
            conn.request("POST", "/internal/dispatch", json.dumps(envelope), {
                "Authorization": "Bearer " + token, "Content-Type": "application/json"})
            response = conn.getresponse()
            require(response.status == 200, "recommendations_http_%s" % response.status)
            return json.load(response)
    return recommendations(day, page)


def unchecked(day, ids):
    """Avoid catalog scans on an unchanged poll. Each lane still reads its own receipts."""
    needed = set()
    for lane in TEMPLATES:
        try:
            con = ledger(lane, False)
            if con is None:
                return ids
            with closing(con):
                records = con.execute("SELECT record FROM batches WHERE day=?", (day,))
                covered = {v for raw, in records for row in [json.loads(raw)]
                           if row["state"] != "not_accepted" for v in row["ids"]}
            needed.update(set(ids) - covered)
        except Exception:
            # An unreadable ledger is surfaced by its lane; the other still proceeds.
            return ids
    return [v for v in ids if v in needed]


def visible(ids):
    # FB resolves a pool as a whole. Defer codes not yet in the hourly catalog so that
    # one pending sync cannot reject every other resource. Use the library's FIFO reader.
    from features.moboreels_library.db import Database, _literal
    from features.moboreels_library.catalog import LANGUAGES
    from features.moboreels_library.settings import Settings
    db = Database(Settings.from_env())
    require(db.settings.institution_user_id, "institution_unavailable")
    found = set()
    for offset in range(0, len(ids), 200):
        values = ",".join(_literal(v) for v in ids[offset:offset + 200])
        sql = """SELECT DISTINCT JSON_OBJECT('code',i.series_code)
            FROM kunlunads_dev.ads_drama_info i FORCE INDEX(scoo)
            JOIN ads_ai.cdreader_koc_drama d ON d.story_id=i.content_id
            WHERE i.app_id=2373 AND i.series_code IN (%s)
            AND d.institution_user_id=%s AND d.project_type=2 AND d.is_show=1
            AND d.lang_id IN (%s)""" % (
                values, _literal(db.settings.institution_user_id), ",".join(map(str, LANGUAGES)))
        found.update(row["code"] for row in db._read(sql))
    return found


def run_channels(action, snapshot):
    # Each release has its own features package. Never mix imports between owners.
    failed = False
    for lane in TEMPLATES:
        try:
            result = subprocess.run(
                [sys.executable, "-B", str(Path(__file__).with_name("channel.py")), action, lane],
                input=json.dumps(snapshot), text=True, timeout=100, check=False)
            failed |= result.returncode != 0
        except Exception as exc:
            print(json.dumps(dict(lane=lane, error=safe_error(exc))), flush=True)
            failed = True
    return int(failed)


def tick(action):
    day = day_now()
    if action == "status":
        return run_channels(action, dict(day=day))
    try:
        snapshot = fetch(day)
        ids = snapshot["ids"] if action == "preview" else unchecked(day, snapshot["ids"])
        available = visible(ids) if ids else set()
        snapshot["deferred"] = [v for v in ids if v not in available]
        snapshot["eligible"] = [v for v in ids if v in available]
        require(day_now() == day, "day_changed")
    except Exception as exc:
        print(json.dumps(dict(day=day, error=safe_error(exc))), flush=True)
        if action == "run":
            run_channels("reconcile", dict(day=day))
        return 1
    print(json.dumps({k: v for k, v in snapshot.items() if k != "eligible"}), flush=True)
    return run_channels(action, snapshot)


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("run", "preview", "status"))
    action = parser.parse_args().action
    sys.path.insert(0, "/opt/moboreels-library/current")
    if action != "run":
        return tick(action)
    import fcntl
    with (ROOT / "watch.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("already_running")
            return 0
        return tick(action)


if __name__ == "__main__":
    sys.exit(main())
