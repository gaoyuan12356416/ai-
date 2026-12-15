"""Lifetime target-account drama capacity across X template runs."""
from collections import Counter
from contextlib import closing

LIMIT = 2


def automatic_selection(snapshot):
    # A direct operator target must never be replaced with an unrelated title.
    return not any(snapshot.get(key) for key in
                   ('hit_drama_publish', 'hit_material_publish', 'candidate_pool'))


def full(conn, db_path, account_id, content_id=None):
    """Count one task once, including pending delivery and ambiguous attempts.

    The old automatic publisher is retired. Its receipts still count for
    accounts that moved to Tag. Keep offline/test stores self-contained.
    """
    from features.x_material_effects.reuse import AUTO_PATHS, readonly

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
        with closing(readonly(AUTO_PATHS['ordinary'])) as old:
            add(old)
    return {key for key, n in counts.items() if n >= LIMIT}
