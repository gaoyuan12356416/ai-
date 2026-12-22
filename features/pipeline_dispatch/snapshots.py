"""Incremental task counters; installation and each transition are atomic."""

FIELDS = ("channel", "owner_tenant_key", "owner_user_id", "required_module", "stage", "status", "finished_at")
VERSION = 2
TRIGGERS = ("pipeline_monitor_count_insert", "pipeline_monitor_count_update", "pipeline_monitor_count_delete")

# Window-independent membership. Historical successes stay in the existing
# time index. An open task must appear exactly once even if it finished today.
OPEN_FIELDS = FIELDS[:-1] + ("node_id",)
OPEN_STATUSES = ("queued", "ready", "running", "legacy_running", "backlog_paused", "unknown")
OPEN_TRIGGERS = tuple("pipeline_monitor_open_" + name for name in (
    "add", "remove", "insert", "update", "delete", "published", "withdrawn", "moved"))


def _install_open(connection):
    names = ",".join(OPEN_FIELDS)
    signature = ",".join(name + " TEXT NOT NULL" for name in OPEN_FIELDS)
    old = {r[0] for r in connection.execute(
        "SELECT name FROM sqlite_master WHERE name LIKE 'pipeline_monitor_open%'")}
    connection.execute("CREATE TABLE IF NOT EXISTS pipeline_monitor_open (id INTEGER PRIMARY KEY,"
                       + signature + ",anomaly_at TEXT)")
    connection.execute("CREATE TABLE IF NOT EXISTS pipeline_monitor_open_counts (" + signature +
                       ",n INTEGER NOT NULL,PRIMARY KEY(" + names + ")) WITHOUT ROWID")
    connection.execute("CREATE INDEX IF NOT EXISTS pipeline_monitor_open_time ON pipeline_monitor_open(anomaly_at) "
                       "WHERE status IN ('failed','unknown')")
    connection.execute("CREATE INDEX IF NOT EXISTS pipeline_monitor_open_owner ON pipeline_monitor_open("
                       "owner_tenant_key,owner_user_id,id)")
    if set(OPEN_TRIGGERS + ("pipeline_monitor_open", "pipeline_monitor_open_counts")) <= old:
        return
    for trigger in OPEN_TRIGGERS:
        connection.execute("DROP TRIGGER IF EXISTS " + trigger)
    connection.execute("DELETE FROM pipeline_monitor_open")
    connection.execute("DELETE FROM pipeline_monitor_open_counts")
    # Trigger bodies and the one-time seed share the exact receipt predicate.
    statuses = str(OPEN_STATUSES + ("failed",))
    populate = (
        "INSERT INTO pipeline_monitor_open SELECT j.id," + names + ","
        "COALESCE(NULLIF(j.finished_at,''),NULLIF(j.started_at,''),NULLIF(j.scheduled_at,''),"
        "NULLIF(j.source_created_at,'')) FROM pipeline_job j WHERE j.status IN " + statuses +
        " AND (j.status<>'failed' OR (j.source_status NOT IN "
        "('skipped','cancelled','canceled','abandoned','duplicate','no_candidate') AND NOT EXISTS "
        "(SELECT 1 FROM pipeline_publication p WHERE p.source_key=j.source_key)))")
    connection.execute(populate)
    connection.execute("INSERT INTO pipeline_monitor_open_counts SELECT " + names +
                       ",COUNT(*) FROM pipeline_monitor_open GROUP BY " + names)

    def trigger(i, event, action):
        connection.execute("CREATE TRIGGER " + OPEN_TRIGGERS[i] + " AFTER " + event +
                           " BEGIN " + action + "; END")

    same = " AND ".join(name + "=OLD." + name for name in OPEN_FIELDS)
    trigger(0, "INSERT ON pipeline_monitor_open",
            "INSERT INTO pipeline_monitor_open_counts VALUES(" + ",".join("NEW." + f for f in OPEN_FIELDS)
            + ",1) ON CONFLICT(" + names + ") DO UPDATE SET n=n+1")
    trigger(1, "DELETE ON pipeline_monitor_open",
            "UPDATE pipeline_monitor_open_counts SET n=n-1 WHERE " + same +
            "; DELETE FROM pipeline_monitor_open_counts WHERE n=0 AND " + same)
    add = populate + " AND j.id=NEW.id"
    remove = "DELETE FROM pipeline_monitor_open WHERE id=OLD.id"
    watched = OPEN_FIELDS + ("id", "source_key", "source_status", "finished_at", "started_at",
                             "scheduled_at", "source_created_at")
    changed = " OR ".join("OLD." + f + " IS NOT NEW." + f for f in watched)
    trigger(2, "INSERT ON pipeline_job WHEN NEW.status IN " + statuses, add)
    trigger(3, "UPDATE OF " + ",".join(watched) + " ON pipeline_job WHEN "
            "(OLD.status IN " + statuses + " OR NEW.status IN " + statuses + ") AND (" + changed + ")",
            remove + "; " + add)
    trigger(4, "DELETE ON pipeline_job WHEN OLD.status IN " + statuses, remove)
    # A publication closes failed rows for that source across both stages.
    # Unknown post-publication work remains open until explicitly reconciled.
    close = ("DELETE FROM pipeline_monitor_open WHERE id IN "
             "(SELECT id FROM pipeline_job WHERE source_key=NEW.source_key AND status='failed')")
    reopen = populate + " AND j.status='failed' AND j.source_key=OLD.source_key"
    trigger(5, "INSERT ON pipeline_publication", close)
    trigger(6, "DELETE ON pipeline_publication", reopen)
    trigger(7, "UPDATE OF source_key ON pipeline_publication WHEN OLD.source_key IS NOT NEW.source_key",
            close + "; " + reopen)

# One predecessor is the common case. Keep multi-parent jobs in a separate
# bucket so that every parent can be checked, even if it is not the first.
# Missing/empty/malformed metadata has no links and needs no index entry.
ANCESTOR_KEY = (
    "CASE WHEN json_valid(source_meta_json) THEN CASE "
    "WHEN json_array_length(source_meta_json,'$.ancestor_source_keys')>1 THEN '' "
    "ELSE json_extract(source_meta_json,'$.ancestor_source_keys[0]') END END"
)


def install_lookup_indexes(connection):
    # Cover the publication-to-job timing join. Including hold_reason is
    # necessary for SQLite 3.26 to avoid reading the large payload rows.
    connection.execute("CREATE INDEX IF NOT EXISTS pipeline_monitor_clock "
                       "ON pipeline_job(id,hold_reason,started_at,scheduled_at)")
    connection.execute("CREATE INDEX IF NOT EXISTS pipeline_monitor_publications "
                       "ON pipeline_publication(channel,published_at,job_id,owner_tenant_key,owner_user_id,required_module)")
    connection.execute("CREATE INDEX IF NOT EXISTS pipeline_monitor_ancestor ON pipeline_job(("
                       + ANCESTOR_KEY + ")) WHERE (" + ANCESTOR_KEY + ") IS NOT NULL")
    # Only exceptional rows need historical source/receipt checks. Keep this
    # index small and avoid fetching payloads to classify old failures.
    connection.execute(
        "CREATE INDEX IF NOT EXISTS pipeline_monitor_exceptions ON pipeline_job("
        "channel,status,finished_at,source_status,source_key,stage,hold_reason,"
        "started_at,scheduled_at,source_created_at,owner_tenant_key,owner_user_id,required_module,node_id) "
        "WHERE status IN ('failed','unknown')")


def install(connection):
    names = ",".join(FIELDS)
    connection.execute("SAVEPOINT pipeline_monitor_install")
    try:
        existed = connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='pipeline_monitor_counts'").fetchone()
        connection.execute("CREATE TABLE IF NOT EXISTS pipeline_monitor_counts (" + ",".join(name + " TEXT NOT NULL" for name in FIELDS) + ", n INTEGER NOT NULL, PRIMARY KEY(" + names + ")) WITHOUT ROWID")
        connection.execute("CREATE TABLE IF NOT EXISTS pipeline_monitor_snapshot_schema (id INTEGER PRIMARY KEY CHECK(id=1),version INTEGER NOT NULL)")
        version = connection.execute("SELECT version FROM pipeline_monitor_snapshot_schema WHERE id=1").fetchone()
        installed = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='trigger' AND name LIKE 'pipeline_monitor_count_%'")}
        rebuild = not existed or not version or version[0] != VERSION or not set(TRIGGERS).issubset(installed)
        connection.execute("CREATE INDEX IF NOT EXISTS pipeline_monitor_counts_time ON pipeline_monitor_counts(channel,status,finished_at)")
        connection.execute("CREATE INDEX IF NOT EXISTS pipeline_monitor_counts_owner_time ON pipeline_monitor_counts(owner_tenant_key,owner_user_id,channel,status,finished_at)")
        install_lookup_indexes(connection)
        _install_open(connection)
        if rebuild:
            for trigger in TRIGGERS:
                connection.execute("DROP TRIGGER IF EXISTS " + trigger)
            connection.execute("DELETE FROM pipeline_monitor_counts")
            connection.execute("INSERT INTO pipeline_monitor_counts SELECT " + names + ",COUNT(*) FROM pipeline_job WHERE hold_reason<>'metadata_only' GROUP BY " + names)
            predicate = " AND ".join(name + "=OLD." + name for name in FIELDS)
            remove = "UPDATE pipeline_monitor_counts SET n=n-1 WHERE OLD.hold_reason<>'metadata_only' AND " + predicate + "; DELETE FROM pipeline_monitor_counts WHERE n=0 AND " + predicate + ";"
            insert = "INSERT INTO pipeline_monitor_counts(" + names + ",n) SELECT " + ",".join("NEW." + name for name in FIELDS) + ",1 WHERE NEW.hold_reason<>'metadata_only' ON CONFLICT(" + names + ") DO UPDATE SET n=n+1;"
            connection.execute("CREATE TRIGGER " + TRIGGERS[0] + " AFTER INSERT ON pipeline_job BEGIN " + insert + " END")
            connection.execute("CREATE TRIGGER " + TRIGGERS[1] + " AFTER UPDATE OF " + names + ",hold_reason ON pipeline_job BEGIN " + remove + insert + " END")
            connection.execute("CREATE TRIGGER " + TRIGGERS[2] + " AFTER DELETE ON pipeline_job BEGIN " + remove + " END")
            connection.execute("INSERT INTO pipeline_monitor_snapshot_schema VALUES(1,?) ON CONFLICT(id) DO UPDATE SET version=excluded.version", (VERSION,))
        connection.execute("RELEASE SAVEPOINT pipeline_monitor_install")
    except BaseException:
        connection.execute("ROLLBACK TO SAVEPOINT pipeline_monitor_install")
        connection.execute("RELEASE SAVEPOINT pipeline_monitor_install")
        raise
