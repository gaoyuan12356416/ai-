"""Persistent raw DramaWave metadata for the X portrait refresh. Caller holds refresh.lock."""
from collections import defaultdict
import json
import zlib

from features.social_analytics.warehouse_refresh import atomic_json


RESOURCE = 'kunlunads_dev.ads_drama_resource'
INFO = 'kunlunads_dev.ads_drama_info'
WEEK = 7 * 86400
OVERLAP = 300


def source_keys(ids):
    return ','.join('0x' + cid.encode('utf-8').hex() for cid in ids)


def source_markers(query, ids):
    membership = {}
    info = defaultdict(list)
    for start in range(0, len(ids), 400):
        keys = source_keys(ids[start:start + 400])
        # The content_id secondary index contains the primary key. Count all products
        # here to detect deletions and moves without visiting episode records.
        for cid, count, checksum in query(f"""
                SELECT HEX(JSON_ARRAY(content_id,COUNT(*),BIT_XOR(id)))
                FROM {RESOURCE} FORCE INDEX(content_id) WHERE content_id IN ({keys})
                GROUP BY content_id,BINARY content_id"""):
            membership[cid] = [count, checksum]
        # The info table has few rows per drama. Fingerprint its exact distinct
        # projection, including NULLs, so independent type changes are detected.
        for cid, digest in query(f"""
                SELECT DISTINCT HEX(JSON_ARRAY(content_id,
                    SHA2(JSON_ARRAY(language,series_code,resource_type),256)))
                FROM {INFO} FORCE INDEX(ac) WHERE app_id=1479 AND content_id IN ({keys})"""):
            info[cid].append(digest)
    return membership, {cid: sorted(values) for cid, values in info.items()}


def touched_resources(query, ids, since, until):
    if not ids:
        return set()
    statuses = query(f"""SELECT HEX(JSON_ARRAY(drama_status)) FROM
        (SELECT DISTINCT drama_status FROM {RESOURCE} FORCE INDEX(duac)) states""")
    if not statuses:
        return set()
    status_values = ','.join(str(int(row[0])) for row in statuses)
    changed = set()
    # duac starts with (drama_status, updated_at) and covers content_id.
    for start in range(0, len(ids), 2000):
        keys = source_keys(ids[start:start + 2000])
        for lower in range(since, until, 3600):
            upper = min(lower + 3600, until)
            rows = query(f"""SELECT DISTINCT HEX(JSON_ARRAY(content_id)) FROM {RESOURCE}
                FORCE INDEX(duac) WHERE drama_status IN ({status_values})
                  AND updated_at>=FROM_UNIXTIME({lower}) AND updated_at<FROM_UNIXTIME({upper})
                  AND content_id IN ({keys})""")
            changed.update(row[0] for row in rows)
    return changed


def next_audit(cid, now):
    # Spread reconciliation of late or backdated source edits across the week.
    slot = zlib.crc32(cid.encode('utf-8')) % WEEK
    return now + WEEK - (now - slot) % WEEK


def load_cache(path):
    try:
        data = json.loads(path.read_bytes())
        if data['version'] == 1 and isinstance(data['entries'], dict) and type(data['watermark']) is int:
            return data
    except FileNotFoundError:
        pass
    except (KeyError, TypeError, ValueError):
        pass
    return {'entries': {}, 'watermark': 0}


def cached_metadata(path, reader, ids, collect_labels, collect_info):
    ids = sorted(set(ids))
    stats = dict(total=len(ids), probe_queries=0, label_queries=0, info_queries=0)

    def probe(sql):
        stats['probe_queries'] += 1
        return reader.query([sql], timeout=60)

    now = int(probe('SELECT HEX(JSON_ARRAY(UNIX_TIMESTAMP()))')[0][0])
    cache = load_cache(path)
    since = cache['watermark']
    # A long outage is cheaper to reconcile once than to scan many change windows.
    previous = cache['entries'] if 0 < since <= now and now - since <= 86400 else {}
    membership, info_keys = source_markers(probe, ids)
    retained = [cid for cid in ids if cid in previous]
    try:
        touched = touched_resources(probe, retained, since - OVERLAP, now) if retained else set()
    except RuntimeError as exc:
        if str(exc) not in {'source_query_failed_3024', 'source_query_failed_1317'}:
            raise
        # During a large upstream update, the original bounded reads still work.
        touched = set(retained)
        stats['change_probe_timed_out'] = True
    label_ids, info_ids = [], []
    entries = {}
    for cid in ids:
        old = previous.get(cid, {})
        if not isinstance(old, dict):
            old = {}
        members = membership.get(cid, [])
        signature = info_keys.get(cid, [])
        if (cid in touched or old.get('members') != members
                or not isinstance(old.get('audit_after'), int) or old['audit_after'] <= now
                or not isinstance(old.get('labels'), list)):
            label_ids.append(cid)
        if old.get('signature') != signature or not isinstance(old.get('info'), list):
            info_ids.append(cid)
        entries[cid] = dict(old, members=members, signature=signature)

    for wanted, collect, field in [(label_ids, collect_labels, 'labels'), (info_ids, collect_info, 'info')]:
        wanted_set = set(wanted)
        for cid in wanted:
            entries[cid][field] = []
        for row in collect(reader, wanted, stats):
            cid = row['content_id']
            if cid in wanted_set:
                entries[cid][field].append(row)
    for cid in label_ids:
        entries[cid]['audit_after'] = next_audit(cid, now)
    atomic_json(path, dict(version=1, watermark=now, entries=entries))
    stats.update(new=len(ids)-len(retained), touched=len(touched),
                 labels_read=len(label_ids), labels_reused=len(ids)-len(label_ids), info_read=len(info_ids))
    return ([row for cid in ids for row in entries[cid]['labels']],
            [row for cid in ids for row in entries[cid]['info']], stats)
