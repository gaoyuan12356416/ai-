"""Lifetime target-account drama capacity across X template runs."""
from collections import Counter
from contextlib import closing
from pathlib import Path
import sqlite3

LIMIT = 2


def automatic_selection(snapshot):
    # A direct operator target must never be replaced with an unrelated title.
    return not any(snapshot.get(key) for key in
                   ('hit_drama_publish', 'hit_material_publish', 'candidate_pool'))


def _legacy_reader(path):
    """The retired account DB lives on a read-only mount in x-tag-auto.

    SQLite can try to create -shm/-wal even for mode=ro on a checkpointed
    WAL database. Never ignore an existing WAL or a rollback journal.
    """
    from features.x_material_effects.reuse import readonly
    db = Path(path).resolve()
    if any(Path(str(db) + suffix).exists() for suffix in ('-wal', '-journal')):
        return readonly(db)
    return sqlite3.connect(db.as_uri() + '?mode=ro&immutable=1', uri=True, timeout=10)


def full(conn, db_path, account_id, content_id=None):
    """Count one task once, including pending delivery and ambiguous attempts.

    The old automatic publisher is retired. Its receipts still count for
    accounts that moved to Tag. Keep offline/test stores self-contained.
    """
    from features.x_material_effects.reuse import AUTO_PATHS

    sql = """
        SELECT COALESCE(json_extract(selection_json,'$.drama.catalog'),'dramawave') AS catalog,
               content_id, COUNT(*)
        FROM x_auto_task
        WHERE account_id=? AND content_id<>'' AND (
            status IN ('reserved','preparing','ready','publishing','reconciling','unknown','published')
            OR (status IN ('pending','selecting','retry_wait') AND material_id<>'')
            OR unknown_outcome=1 OR publish_id<>'')
    """
    params = [str(account_id)]
    if content_id is not None:
        sql += " AND content_id=?"
        params.append(content_id)
    sql += " GROUP BY catalog,content_id"
    counts = Counter()

    def add(db):
        for catalog, cid, n in db.execute(sql, params):
            counts[catalog, cid] += n

    add(conn)
    if str(db_path) == AUTO_PATHS['tag']:
        with closing(_legacy_reader(AUTO_PATHS['ordinary'])) as old:
            add(old)
    return {key for key, n in counts.items() if n >= LIMIT}
