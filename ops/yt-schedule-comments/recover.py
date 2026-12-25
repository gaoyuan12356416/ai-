"""Recover a manifest of self-blocked global-pool schedules. No YouTube writes here.

Run on the CPU with the existing YouTube runtime and credentials. The only
publication path is the original dispatcher, which must claim and recheck the
video and persist comment intent before granting a worker one comment write.
"""
import argparse
import datetime as dt
import json
import re
import sqlite3
import time
from contextlib import closing
from pathlib import Path

import requests


class Skip(Exception):
    pass


def require(ok, reason):
    if not ok:
        raise Skip(reason)


def utc():
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def stamp(t):
    return dt.datetime.fromisoformat(t.replace("Z", "+00:00")).astimezone(
        dt.timezone.utc).isoformat(timespec="milliseconds")


def dump(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def fetch(conn, sql, *params):
    row = conn.execute(sql, params).fetchone()
    require(row is not None, "missing_record")
    return dict(row)


def validate(conn, task_id, expected):
    vid, due, jid, code = expected
    key, resource = "youtube:publish:" + task_id, "youtube:task:" + task_id
    t = fetch(conn, """SELECT p.* FROM native.drama_youtube_publish p
        JOIN native.youtube_channel_pool_item i ON i.preparation_id=p.preparation_id
        AND i.channel_id=p.channel_id AND i.material_id=p.source_material_id
        WHERE p.id=? AND i.global_pool=1 AND i.state='bound'""", task_id)
    j = fetch(conn, "SELECT * FROM pipeline_job WHERE id=? AND source_key=?", jid, key)
    require(t["video_id"] == vid and t["publish_at"] == t["schedule_confirmed_publish_at"] == due
            and t["pipeline_dispatch_key"] == key and t["workflow"] == "reviewed_thumbnail"
            and t["channel_id"] == j["account_label"] and t["privacy_status"] == "public"
            and t["status"] == "scheduled" and t["schedule_status"] == "armed"
            and t["schedule_command_status"] == "confirmed" and not t["schedule_command"]
            and not t["schedule_operation_id"] and not t["unknown_outcome"]
            and not t["lease_owner"] and not t["lease_expires_at_utc"]
            and t["thumbnail_status"] == t["processing_status"] == "succeeded"
            and t["comment_status"] == "queued" and not t["comment_id"]
            and not t["comment_attempt_count"] and not t["error_code"]
            and "/youtube/" + code + ".html" in t["comment_text"], "native_state_changed")
    require(j["status"] == "ready" and j["stage"] == j["family"] == "publish"
            and j["channel"] == "youtube" and str(j["source_id"]) == task_id
            and not any(j[k] for k in ("hold_reason", "external_intent", "grandfathered", "error_code"))
            and j["generation"] > 0 and json.loads(j["resource_keys_json"]) == [resource]
            and json.loads(j["payload_json"]).get("continuation") == {"video_id": vid, "scheduled_at": due}
            and stamp(j["scheduled_at"]) == stamp(due), "dispatch_state_changed")
    proof = json.loads(j["canonical_receipt"])
    native = json.loads(fetch(conn, """SELECT receipt_json FROM native.pipeline_youtube_claim
        WHERE source_key=? AND stage='publish' AND generation=?""", key, j["generation"])["receipt_json"])
    require(proof.get("source_key") == key and proof.get("publish_id") == vid
            and proof.get("status") == native.get("status") == "scheduled"
            and native.get("video_id") == vid and native.get("publish_at") == due
            and not native.get("comment_id"), "receipt_conflict")
    require(conn.execute("""SELECT 1 FROM pipeline_legacy_resource
        WHERE resource_key=? AND job_id=?""", (resource, jid)).fetchone(), "not_self_blocked")
    require(not conn.execute("SELECT 1 FROM pipeline_resource WHERE resource_key=? OR job_id=?",
                            (resource, jid)).fetchone(), "live_resource")
    require(conn.execute("""SELECT 1 FROM pipeline_checkpoint WHERE job_id=? AND generation=?
        AND phase IN ('youtube_visibility','youtube_schedule_readback')""", (jid, j["generation"])).fetchone()
            and conn.execute("SELECT 1 FROM pipeline_receipt WHERE job_id=? AND generation=?",
                             (jid, j["generation"])).fetchone(), "receipt_missing")
    require(not conn.execute("""SELECT 1 FROM pipeline_operation WHERE job_id=?
        AND (operation='youtube_comment' OR status!='completed')""", (jid,)).fetchone()
            and not conn.execute("""SELECT 1 FROM native.pipeline_youtube_operation
                WHERE source_key=? AND operation='youtube_comment'""", (key,)).fetchone()
            and not conn.execute("SELECT 1 FROM pipeline_publication WHERE source_key=?", (key,)).fetchone(),
            "prior_intent_or_publication")
    return t, j


class Owner:
    def __init__(self):
        from youtube import services
        _, self.repo, self.client = services()
        self.tokens = {}
        self.session = requests.Session()
        self.session.trust_env = False

    def token(self, t):
        key = tuple(t[k] for k in ("app_id", "channel_local_id", "youtube_account_id", "channel_id"))
        if key not in self.tokens:
            cred = self.repo.credential(app_id=key[0], channel_local_id=key[1],
                                        account_id=key[2], expected_channel_id=key[3])
            require(cred.capabilities["comment_eligible"], "comment_scope")
            token = self.client.refresh_access_token(cred)
            self.client.verify_channel_identity(token, key[3])
            self.tokens[key] = token
        return self.tokens[key]

    def get(self, t, endpoint, **params):
        result = self.session.get("https://www.googleapis.com/youtube/v3/" + endpoint,
                                  headers={"Authorization": "Bearer " + self.token(t)},
                                  params=params, timeout=(5, 20), allow_redirects=False)
        if result.status_code != 200:
            reason = result.json().get("error", {}).get("errors", [{}])[0].get("reason", "")
            raise Skip("youtube_%s_%s" % (result.status_code, re.sub("[^a-zA-Z_]", "", reason)[:50]))
        return result.json()

    def inspect(self, t, future):
        vid, channel = t["video_id"], t["channel_id"]
        body = self.get(t, "videos", id=vid, part="snippet,status",
                        fields="items(id,snippet(channelId,publishedAt),status(privacyStatus,uploadStatus,publishAt))")
        require(len(body["items"]) == 1, "video_unavailable")
        item = body["items"][0]
        status = item["status"]
        require(item["id"] == vid and item["snippet"]["channelId"] == channel
                and status["uploadStatus"] == "processed", "video_mismatch")
        if future:
            require(status["privacyStatus"] == "private" and status.get("publishAt") == t["publish_at"]
                    and t["publish_at"] > utc(), "schedule_changed")
            return {"action": "restore_appointment"}
        require(status["privacyStatus"] == "public" and utc() >= t["publish_at"], "not_public")
        actual = item["snippet"]["publishedAt"]
        require(stamp(t["publish_at"]) <= stamp(actual) <= stamp(utc()), "publication_time_conflict")
        matches = []
        # A held comment is not public and still prevents duplicate writing.
        for bucket in ("heldForReview", "published"):
            page = None
            seen = set()
            while True:
                result = self.get(t, "commentThreads", part="snippet", videoId=vid, order="time",
                                  moderationStatus=bucket, textFormat="plainText", pageToken=page, maxResults=100)
                for thread in result["items"]:
                    root = thread["snippet"]
                    require(root["videoId"] == vid and root["channelId"] == channel, "wrong_thread")
                    obj = root["topLevelComment"]
                    sp = obj["snippet"]
                    author = sp.get("authorChannelId", {}).get("value")
                    msg = (sp.get("textOriginal") or sp.get("textDisplay") or "").strip()
                    if author == channel:
                        require(bucket == "published" and sp.get("moderationStatus", bucket) == bucket,
                                "held_owner_comment")
                        require(msg == t["comment_text"].strip(), "other_owner_comment")
                        require(re.fullmatch(r"[\w-]{1,255}", obj["id"]) and sp["publishedAt"],
                                "comment_id_missing")
                        matches.append((obj["id"], sp["publishedAt"]))
                    elif msg == t["comment_text"].strip() or any(
                            link in msg for link in re.findall(r"/youtube/\d+\.html", t["comment_text"])):
                        raise Skip("matching_link_needs_review")
                page = result.get("nextPageToken")
                if not page:
                    break
                require(page not in seen, "incomplete_pagination")
                seen.add(page)
        require(len(matches) <= 1, "multiple_matches")
        if matches:
            return dict(action="adopt_existing", published=actual, comment_id=matches[0][0],
                        comment_time=matches[0][1])
        return dict(action="comment_only", published=actual)

def publish_proof(c, t, j, result, now):
    """Use the platform timestamp for overdue videos, not the repair time."""
    from features.drama_synthesis.core import _video_sync_payload, _comment_sync_payload
    vid, actual = t["video_id"], result["published"]
    cid = result.get("comment_id", "")
    ct = result.get("comment_time", "")
    key = t["pipeline_dispatch_key"]
    c.execute("""UPDATE native.drama_youtube_publish SET status='published',video_state='published',
        video_published_at_utc=?,public_status='succeeded',schedule_status='published',
        schedule_event_at=?,schedule_next_check_at='',reviewed_phase=?,comment_status=?,
        comment_id=?,comment_published_at_utc=?,sync_status='pending',updated_at_utc=?,
        pipeline_dispatch_key=? WHERE id=?""",
        (actual, now, "complete" if cid else "comment", "published" if cid else "queued",
         cid, ct, now, "" if cid else key, t["id"]))
    video = _video_sync_payload(t, vid, actual)
    entities = [("video", vid, video), ("publish_log", str(t["id"]), video)]
    if cid:
        entities.append(("comment", cid, _comment_sync_payload(t, cid, ct)))
    for kind, external, data in entities:
        c.execute("""INSERT OR IGNORE INTO native.drama_youtube_sync_outbox
          (publish_id,entity_kind,external_id,payload_json,status,created_at_utc,updated_at_utc)
          VALUES(?,?,?,?,'pending',?,?)""", (t["id"], kind, external, dump(data), now, now))
    c.execute("""INSERT INTO native.drama_youtube_publish_event
        (task_id,phase,outcome,safe_detail,created_at_utc) VALUES(?,?,?,?,?)""",
        (t["id"], "platform_readback", "public", dump(dict(result, video_id=vid)), now))
    proof = dict(source_key=key, source_id=str(t["id"]), status="published", publish_id=vid,
                 video_published=True, video_published_at=actual, published_at="")
    if cid:
        c.execute("""INSERT INTO native.drama_youtube_publish_event
            (task_id,phase,outcome,safe_detail,created_at_utc) VALUES(?,?,?,?,?)""",
            (t["id"], "comment_readback", "published", dump(result), now))
        c.execute("""UPDATE pipeline_job SET status='published',source_status='published',
            canonical_receipt=?,updated_at=?,finished_at=? WHERE id=?""",
            (dump(proof), stamp(now), stamp(now), j["id"]))
        c.execute("""INSERT INTO pipeline_publication(source_key,job_id,channel,owner_user_id,
            owner_tenant_key,required_module,node_id,publish_id,published_at,proof_json)
            VALUES(?,?,?,?,?,?,?,?,?,?)""", (key, j["id"], "youtube", j["owner_user_id"],
            j["owner_tenant_key"], j["required_module"], j["node_id"], vid, stamp(actual), dump(proof)))
    else:
        # The existing native comment-only protocol rechecks public visibility.
        # No upload or visibility operation is permitted for this descriptor.
        payload = json.loads(j["payload_json"])
        payload["continuation"] = dict(kind="comment", video_id=vid, scheduled_at=actual)
        c.execute("""UPDATE pipeline_job SET source_status='published',payload_json=?,
            canonical_receipt=?,updated_at=? WHERE id=?""", (dump(payload), dump(proof), stamp(now), j["id"]))


def apply(c, task_id, expected, before, result):
    # Never hold either writer while calling a network service.
    with c:
        c.execute("BEGIN IMMEDIATE")
        t, j = validate(c, task_id, expected)
        require(t == before, "native_changed_during_lookup")
        now = utc()
        if result["action"] == "restore_appointment":
            require(t["publish_at"] > now, "appointment_now_due")
        else:
            publish_proof(c, t, j, result, now)
        count = c.execute("""DELETE FROM pipeline_legacy_resource
            WHERE job_id=? AND resource_key=?""", (j["id"], "youtube:task:" + task_id)).rowcount
        require(count == 1, "fence_changed")
        c.execute("""INSERT INTO pipeline_event(job_id,event_type,details_json,created_at)
            VALUES(?,?,?,?)""", (j["id"], "youtube_verified_schedule_recovery",
                                 dump(dict(result, video_id=t["video_id"], generation=j["generation"])), stamp(now)))


def main():
    p = argparse.ArgumentParser()
    p.add_argument("manifest", type=Path)
    p.add_argument("--dispatch", required=True)
    p.add_argument("--native", required=True)
    p.add_argument("--group", choices=("future", "due"), required=True)
    p.add_argument("--ids", nargs="+")
    p.add_argument("--apply", action="store_true")
    args = p.parse_args()
    targets = json.loads(args.manifest.read_text())
    owner = Owner()
    mode = "rw" if args.apply else "ro"
    with closing(sqlite3.connect("file:" + args.dispatch + "?mode=" + mode, uri=True, timeout=5)) as c:
        c.row_factory = sqlite3.Row
        c.execute("ATTACH DATABASE ? AS native", ("file:" + args.native + "?mode=" + mode,))
        for tid in sorted(args.ids or targets, key=lambda x: targets[x][1]):
            expected = targets[tid]
            future = expected[1] > utc()
            if future != (args.group == "future"):
                continue
            try:
                t, j = validate(c, tid, expected)
                result = owner.inspect(t, future)
                if args.apply:
                    apply(c, tid, expected, t, result)
                print(dump(dict(result, task=tid, vid=expected[0], applied=args.apply, at=utc())), flush=True)
                if args.apply and result["action"] == "comment_only":
                    time.sleep(3)
            except Exception as ex:
                reason = str(ex) if isinstance(ex, Skip) else getattr(ex, "code", type(ex).__name__)
                print(dump(dict(task=tid, at=utc(), skip=reason)), flush=True)


if __name__ == "__main__":
    main()
