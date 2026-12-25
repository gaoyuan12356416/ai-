"""Check exact YouTube receipts from a different channel. Finite manifest only."""
import argparse
import json
import sqlite3
import time
from contextlib import closing
from datetime import datetime
from pathlib import Path

from recover import Owner, Skip, apply, dump, fetch, require, utc, validate


def public_comment(owner, viewer, t):
    require(viewer["channel_id"] != t["channel_id"], "independent_viewer_missing")
    seen, own = set(), []
    page = None
    while True:
        data = owner.get(viewer, "commentThreads", part="snippet", videoId=t["video_id"],
                         textFormat="plainText", maxResults=100, order="time", pageToken=page)
        for thread in data["items"]:
            root = thread["snippet"]
            require(root["videoId"] == t["video_id"] and root["channelId"] == t["channel_id"],
                    "thread_mismatch")
            top = root["topLevelComment"]
            sp = top["snippet"]
            if sp.get("authorChannelId", {}).get("value") == t["channel_id"]:
                text = (sp.get("textOriginal") or sp.get("textDisplay") or "").strip()
                if text == t["comment_text"].strip() or top["id"] == t["comment_id"]:
                    require(text == t["comment_text"].strip(), "comment_text_mismatch")
                    own.append((top["id"], sp["publishedAt"]))
        page = data.get("nextPageToken")
        if not page:
            break
        require(page not in seen, "incomplete_pagination")
        seen.add(page)
    require(len(own) <= 1, "multiple_owner_matches")
    require(own and own[0][0] == t["comment_id"], "not_publicly_verified")
    return own[0][1]


def verify(c, owner, viewers, tid, expected, ensure):
    vid, due, jid, code = expected
    t = fetch(c, "SELECT * FROM native.drama_youtube_publish WHERE id=?", tid)
    j = fetch(c, "SELECT status,source_key FROM pipeline_job WHERE id=?", jid)
    require(t["video_id"] == vid and t["publish_at"] == due
            and j["source_key"] == "youtube:publish:" + tid
            and "/youtube/" + code + ".html" in t["comment_text"], "identity_changed")
    if (ensure and t["status"] == "scheduled" and j["status"] == "ready"
            and c.execute("SELECT 1 FROM pipeline_legacy_resource WHERE job_id=?", (jid,)).fetchone()):
        # Only the identical confirmed self-fence may be reconciled. The
        # double check in apply() still runs after owner/held thread checks.
        before, _ = validate(c, tid, expected)
        action = owner.inspect(before, False)
        apply(c, tid, expected, before, action)
        return dict(state="reconciled", action=action["action"])
    require(not t["unknown_outcome"] and j["status"] != "unknown", "uncertain_do_not_retry")
    require(t["status"] == j["status"] == t["comment_status"] == "published"
            and t["comment_id"] and t["video_published_at_utc"], "awaiting_receipt")
    require(t["comment_attempt_count"] in (0, 1), "multiple_attempts")
    viewer = next(v for v in viewers if v["channel_id"] != t["channel_id"])
    when = public_comment(owner, viewer, t)
    return dict(state="verified", comment_id=t["comment_id"], comment_time=when,
                attempts=t["comment_attempt_count"], channel_id=t["channel_id"],
                published=t["video_published_at_utc"], job=jid, vid=vid)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("manifest", type=Path)
    p.add_argument("--dispatch", required=True)
    p.add_argument("--native", required=True)
    p.add_argument("--log", required=True, type=Path)
    p.add_argument("--follow-appointments", type=Path,
                   help="Only confirmed restores in this run; stop once checked or 1 hour after due")
    args = p.parse_args()
    targets = json.loads(args.manifest.read_text())
    ensure = bool(args.follow_appointments)
    if ensure:
        receipts = [json.loads(line) for line in args.follow_appointments.read_text().splitlines()]
        targets = {r["task"]: targets[r["task"]] for r in receipts if r.get("applied")
                   and r["action"] == "restore_appointment" and r["vid"] == targets[r["task"]][0]}
    mode = "rw" if ensure else "ro"
    with closing(sqlite3.connect("file:" + args.dispatch + "?mode=" + mode, uri=True, timeout=5)) as c:
        c.row_factory = sqlite3.Row
        c.execute("ATTACH DATABASE ? AS native", ("file:" + args.native + "?mode=" + mode,))
        viewers = [fetch(c, """SELECT channel_id,channel_local_id,app_id,youtube_account_id
            FROM native.drama_youtube_publish WHERE id=? AND video_id=?""", tid, data[0])
                   for tid, data in targets.items()]
        due = {t: datetime.fromisoformat(v[1].replace("Z", "+00:00")).timestamp() for t, v in targets.items()}
        pending = {k: v + 45 for k, v in due.items() if ensure or v <= time.time()}
        owner = Owner()
        expiry = time.time() + 1800
        errors = 0
        with args.log.open("a", encoding="utf-8") as log:
            while pending:
                tid = min(pending, key=pending.get)
                if ensure and pending[tid] > time.time():
                    time.sleep(max(0, pending[tid] - time.time()))
                if time.time() > expiry:
                    owner = Owner()
                    expiry = time.time() + 1800
                try:
                    status = verify(c, owner, viewers, tid, targets[tid], ensure)
                except Exception as ex:
                    reason = str(ex) if isinstance(ex, Skip) else getattr(ex, "code", type(ex).__name__)
                    status = dict(state="review", reason=reason)
                print(dump(dict(status, task=tid, checked=utc())), file=log, flush=True)
                if status["state"] == "verified":
                    del pending[tid]
                elif ensure and time.time() < due[tid] + 3600:
                    pending[tid] = time.time() + (45 if time.time() < due[tid] + 300 else 300)
                else:
                    errors += 1
                    del pending[tid]
        if errors:
            raise SystemExit(1)


if __name__ == "__main__":
    main()
