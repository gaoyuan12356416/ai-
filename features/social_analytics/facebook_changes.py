"""Transactional source change keys for the read-only Facebook attribution collector."""
import hashlib
import re
import uuid

# Only fields consumed by the attribution readers participate.
SOURCES = {
    "fb_auto_task": ("2049", "task", "id", "id run_id template_id template_version page_id material_id content_id status long_url short_url graph_post_id unknown_outcome created_at_utc completed_at_utc moboreels_json"),
    "fb_auto_publish_ledger": ("2049", "task", "task_id", "task_id page_id material_id status graph_post_id unknown_outcome updated_at_utc"),
    "fb_auto_run": ("2049", "run", "id", "id template_id template_version trigger_type"),
    "fb_auto_template": ("2049", "template", "id", "id owner_user_id created_by created_name created_at_utc"),
    "fb_auto_template_version": ("2049", "template", "template_id", "template_id version created_by created_at_utc"),
    "fb_video_task": ("2310", "task", "task_id", "task_id batch_id tenant_key owner_user_id page_id material_id content_id status snapshot_json ledger_id long_url short_url graph_post_id unknown_outcome created_at_utc updated_at_utc source_kind pool_instance_id"),
    "fb_video_link": ("2310", "task", "task_id", "task_id id long_url short_url created_at_utc"),
    "fb_video_batch": ("2310", "batch", "batch_id", "batch_id tenant_key owner_user_id owner_name operation_id created_at_utc"),
    "fb_video_pool_item": ("2310", "task", "task_id", "id tenant_key material_id added_by task_id batch_id created_at_utc page_id config_instance_id"),
    "fb_group_pool_item": ("2310", "task", "task_id", "id tenant_key material_id added_by task_id batch_id created_at_utc"),
    "fb_group_pool_reservation": ("2310", "task", "task_id", "tenant_key material_id item_id run_id task_id"),
    "fb_group_pool_run": ("2310", "group_run", "id", "id tenant_key batch_id"),
}
PARENT_TASKS = {
    "run": "SELECT id FROM fb_auto_task WHERE run_id",
    "template": "SELECT id FROM fb_auto_task WHERE template_id",
    "batch": "SELECT task_id FROM fb_video_task WHERE batch_id",
    "group_run": "SELECT task_id FROM fb_group_pool_reservation WHERE run_id",
}
PREFIX = "social_fb_track_"
TASKS_PER_RUN = 2000


def chunks(values, size=300):
    values = list(values)
    for offset in range(0, len(values), size):
        yield values[offset:offset + size]


def placeholders(values):
    return ",".join("?" for _ in values)


def replacement_triggers(conn, table, site, kind, key):
    """SQLite REPLACE may implicitly delete a different row without firing DELETE triggers."""
    primary = [r[1] for r in sorted(conn.execute("PRAGMA table_info(" + table + ")"), key=lambda r: r[5]) if r[5]]
    constraints = [(primary, "")] if primary else []
    for idx in conn.execute("PRAGMA index_list(" + table + ")"):
        if not idx[2]:
            continue
        cols = [r[2] for r in conn.execute('PRAGMA index_info("' + idx[1].replace('"','""') + '")')]
        clause = ""
        if idx[4]:
            definition = conn.execute("SELECT sql FROM sqlite_master WHERE name=?", (idx[1],)).fetchone()[0]
            clause = " AND (" + re.split(r"\bWHERE\b", definition, maxsplit=1, flags=re.I)[1] + ")"
        if None in cols:
            raise ValueError("expression unique index on tracked table: " + table)
        if (cols, clause) not in constraints:
            constraints.append((cols, clause))
    probes, update_columns = [], {key}
    table_columns = {r[1] for r in conn.execute("PRAGMA table_info(" + table + ")")}
    for cols, clause in constraints:
        if key in cols:
            continue
        update_columns.update(cols)
        update_columns.update(table_columns.intersection(re.findall(r"\w+", clause)))
        match = " AND ".join('"' + c + '"=NEW."' + c + '"' for c in cols)
        probes.append(f"SELECT CAST({key} AS TEXT) AS victim FROM {table} WHERE {match}{clause} "
                      f"AND {key} IS NOT NULL AND {key}<>'' AND {key} IS NOT NEW.{key}")
    if not probes:
        return {}
    victims = " UNION ".join(probes)
    result = {}
    for op in ("INSERT", "UPDATE"):
        name = PREFIX + table + "_replace_" + op.lower()
        body = (f"DELETE FROM social_fb_changes WHERE site='{site}' AND kind='{kind}' AND ref IN ({victims}); "
                f"INSERT INTO social_fb_changes(site,kind,ref) SELECT '{site}','{kind}',victim FROM ({victims});")
        operation = "UPDATE OF " + ",".join(sorted(update_columns)) if op == "UPDATE" else op
        result[name] = f"CREATE TRIGGER {name} BEFORE {operation} ON {table} BEGIN {body} END"
    return result


def trigger_sql(conn):
    result = {}
    for table, (site, kind, key, fields) in SOURCES.items():
        columns = {r[1] for r in conn.execute("PRAGMA table_info(" + table + ")")}
        if not columns:
            continue
        result.update(replacement_triggers(conn, table, site, kind, key))
        tracked = [f for f in fields.split() if f in columns]
        for op, images in (("INSERT", ["NEW"]), ("DELETE", ["OLD"]), ("UPDATE", ["OLD", "NEW"])):
            # Remove the previous key before inserting a new sequence number.
            # This also works inside a publisher's INSERT OR IGNORE/REPLACE.
            body = []
            for image in images:
                ref = image + "." + key
                valid = ref + " IS NOT NULL AND " + ref + " <> ''"
                if table == "fb_auto_template_version":
                    valid += " AND " + image + ".version = 1"
                if image == "OLD" and op == "UPDATE":
                    valid += " AND (OLD." + key + " IS NOT NEW." + key + (" OR OLD.version IS NOT NEW.version" if table == "fb_auto_template_version" else "") + ")"
                match = f"site='{site}' AND kind='{kind}' AND ref=CAST({ref} AS TEXT)"
                body.append(f"DELETE FROM social_fb_changes WHERE {match} AND {valid};")
                body.append(f"INSERT INTO social_fb_changes(site,kind,ref) SELECT '{site}','{kind}',CAST({ref} AS TEXT) WHERE {valid};")
            clause = op
            condition = ""
            if op == "UPDATE":
                clause += " OF " + ",".join(tracked)
                condition = " WHEN " + " OR ".join("OLD." + f + " IS NOT NEW." + f for f in tracked)
            name = PREFIX + table + "_" + op.lower()
            result[name] = f"CREATE TRIGGER {name} AFTER {clause} ON {table}{condition} BEGIN " + " ".join(body) + " END"
    return result


def installed_triggers(conn):
    return dict(conn.execute("SELECT name,sql FROM sqlite_master WHERE type='trigger' AND name GLOB 'social_fb_track_*'"))


def fingerprint(triggers):
    return hashlib.sha256("\n".join(triggers[k] for k in sorted(triggers)).encode()).hexdigest()


def install(conn):
    """One short source-schema transaction. Never change publisher business rows."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute("CREATE TABLE IF NOT EXISTS social_fb_changes(seq INTEGER PRIMARY KEY AUTOINCREMENT, site TEXT NOT NULL, kind TEXT NOT NULL, ref TEXT NOT NULL, UNIQUE(site,kind,ref))")
        conn.execute("CREATE TABLE IF NOT EXISTS social_fb_feed(epoch TEXT NOT NULL, trigger_hash TEXT NOT NULL)")
        expected, existing = trigger_sql(conn), installed_triggers(conn)
        signature = fingerprint(expected)
        saved = conn.execute("SELECT trigger_hash FROM social_fb_feed").fetchone()
        if existing != expected or not saved or saved[0] != signature:
            for name in existing:
                conn.execute('DROP TRIGGER "' + name.replace('"','""') + '"')
            for sql in expected.values():
                conn.execute(sql)
            conn.execute("DELETE FROM social_fb_feed")
            conn.execute("INSERT INTO social_fb_feed VALUES(?,?)", (uuid.uuid4().hex, signature))
        conn.commit()
    except BaseException:
        conn.rollback()
        raise


def position(conn):
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='social_fb_feed'").fetchone():
        return None
    epoch, signature = conn.execute("SELECT epoch,trigger_hash FROM social_fb_feed").fetchone()
    # A migration that adds a tracked table/column or drops a trigger must rebaseline.
    try:
        expected = fingerprint(trigger_sql(conn))
    except ValueError:
        return None
    if signature != fingerprint(installed_triggers(conn)) or signature != expected:
        return None
    head = conn.execute("SELECT COALESCE(MAX(seq),0) FROM social_fb_changes").fetchone()[0]
    return epoch, head


def dirty_ids(source, ledger, site, mark, retry_unresolved):
    ids = set()
    parents = {}
    for kind, ref in source.execute("SELECT kind,ref FROM social_fb_changes WHERE seq>? AND site=?", (mark, site)):
        if kind == "task":
            ids.add(ref)
        else:
            parents.setdefault(kind, []).append(ref)
    for kind, refs in parents.items():
        for batch in chunks(refs):
            sql = PARENT_TASKS[kind] + " IN (" + placeholders(batch) + ")"
            ids.update(str(row[0]) for row in source.execute(sql, batch) if row[0] is not None)
    # Directory changes may resolve previously unfrozen users without a publisher event.
    if not retry_unresolved:
        return ids
    ids.update(r[0] for r in ledger.execute("SELECT record_id FROM social_facebook_identity WHERE site_id=? AND status<>'frozen'", (site,)))
    if site == "2310":
        ids.update(r[0] for r in ledger.execute("SELECT record_id FROM social_facebook_pool_owner WHERE status<>'frozen'"))
    return ids
