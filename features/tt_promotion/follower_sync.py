"""Write the channel directory's follower counts after its hourly homepage refresh."""
from contextlib import closing
from datetime import datetime, timezone
import argparse
import json
import logging
import os
from pathlib import Path

from features.tt_promotion import channels, homepage_bios, profiles


FILENAME = "channel-followers-db.json"
RAW_DIR = Path("/mnt/data-disk/tt-socialkit-follower-input")
CONFIRMED_DIR = Path("/mnt/data-disk/tt-followers-committed")
UPSERT = """INSERT INTO ads_ai.tiktok_channel_followers
    (tenant_key, channel_id, channel_name, username, follower_count, is_active, synced_at_utc)
    VALUES (%s, %s, %s, %s, %s, 1, %s)
    ON DUPLICATE KEY UPDATE channel_name=VALUES(channel_name), username=VALUES(username),
        follower_count=VALUES(follower_count), is_active=1, synced_at_utc=VALUES(synced_at_utc)"""


def directory_rows():
    path = channels.promotion_db()
    facts = channels.public_accounts()
    if facts.get("account_source_available") is False:
        raise RuntimeError("TikTok account directory unavailable")
    bios = homepage_bios.snapshot(path)
    raw_counts = profiles._snapshot(RAW_DIR, "socialkit-fans.json")
    try:
        samples = profiles.account_followers()
    except (OSError, ValueError) as exc:
        logging.getLogger(__name__).warning("TT follower snapshot unavailable: %s", type(exc).__name__)
        samples = {}
    rows = {}
    with closing(channels.readonly(path)) as db:
        db.execute("BEGIN")
        tenants = db.execute("SELECT tenant,account_ids_json FROM promotion_channel_directory")
        for tenant, raw_ids in tenants:
            bindings = {aid: json.loads(raw) for aid, raw in db.execute(
                "SELECT channel_id,payload FROM ttp_backend_binding WHERE tenant=?", (tenant,))}
            catalog = channels.with_backend_accounts(facts, bindings)
            accounts = {str(a.get("source_account_id") or a["account_id"]): a for a in catalog["items"]}
            members = rows[tenant] = []
            for aid in sorted(set(map(str, json.loads(raw_ids)))):
                account = accounts.get(aid, {})
                binding = bindings.get(aid, {})
                url = homepage_bios.source(account, binding)
                metric_account, sample = account, samples.get(aid)
                if raw_counts is not None and (aid in raw_counts or not binding.get("native_channel")):
                    # The legacy table now mirrors our output. Use the independent
                    # SocialKit observation for the fallback, including a real zero.
                    raw = raw_counts.get(aid)
                    metric_account, sample = {"fan_count": raw, "has_metric_snapshot": int(raw is not None)}, None
                count = channels._followers(metric_account, sample, bios.get(url) or {})
                members.append((tenant, int(aid), account.get("account_name") or account.get("display_name") or aid,
                                binding.get("username") or account.get("username") or "", count))
    return rows


def write_snapshot(db, directory, stamp):
    with db.cursor() as cursor:
        cursor.execute("SELECT DATABASE(), @@read_only")
        if cursor.fetchone() != ("ads_ai", 0):
            raise RuntimeError("Expected writable ads_ai database")
        for tenant, members in directory.items():
            if members:
                cursor.executemany(UPSERT, [(*row, stamp) for row in members])
            cursor.execute("""UPDATE ads_ai.tiktok_channel_followers SET is_active=0
                WHERE tenant_key=%s AND is_active=1 AND synced_at_utc < %s""", (tenant, stamp))
    db.commit()


def export_snapshot():
    directory = directory_rows()
    profiles._write_snapshot(channels.promotion_db().parent, FILENAME, {
        "synced_at_utc": datetime.now(timezone.utc).isoformat(), "tenants": directory,
    })


def sync_database():
    import pymysql

    snapshot = json.loads((channels.promotion_db().parent / FILENAME).read_text(encoding="utf-8"))
    directory = snapshot["tenants"]
    stamp = datetime.fromisoformat(snapshot["synced_at_utc"]).astimezone(timezone.utc).replace(tzinfo=None)
    with closing(pymysql.connect(
        host="101.32.56.53", port=63353, database="ads_ai", charset="utf8mb4",
        user=os.environ["TT_FOLLOWERS_MYSQL_USER"], password=os.environ["TT_FOLLOWERS_MYSQL_PASSWORD"],
        connect_timeout=3, read_timeout=8, write_timeout=8, autocommit=False,
    )) as db:
        write_snapshot(db, directory, stamp)
    if os.environ.get("TT_MIRROR_LEGACY_FOLLOWERS") == "1":
        profiles._write_snapshot(CONFIRMED_DIR, "channel-followers.json", snapshot)
    print("TikTok follower counts committed: %d channels, %d tenants, %s UTC"
          % (sum(map(len, directory.values())), len(directory), stamp))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("export", "write"))
    if parser.parse_args().action == "export":
        export_snapshot()
    else:
        sync_database()
