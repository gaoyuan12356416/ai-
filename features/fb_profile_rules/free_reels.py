"""Own-product FreeReels audience cache. No publishing API or ad queue writes."""
import argparse
import gzip
import hashlib
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import closing
from datetime import datetime, timezone, timedelta
import json
import os
from pathlib import Path
import sqlite3
import time
from urllib.parse import urlencode
from urllib.request import Request, build_opener, HTTPRedirectHandler

from . import AUDIENCES, VERSION

DEFAULT = '/mnt/data-disk/fb-profile-rules/freereels.sqlite3'
URL = 'https://admin.mydramawave.com/material/list2'
APP = 'com.freereels.app'


def language(value):
    key = str(value or '').strip().lower().replace('_', '-')
    return {'jp': 'ja', 'pt': 'pt-br'}.get(key, key)


def resolve(cid, data):
    if data.get('code') != 200:
        raise ValueError('upstream_business_error')
    rows = [r for r in (data.get('data') or {}).get('list', [])
            if r.get('id') == cid and r.get('app_id') == APP]
    if not rows:
        raise ValueError('exact_product_drama_not_found')
    if any(not isinstance(r.get('audience_labels'), list) or
           not isinstance(r.get('language'), list) for r in rows):
        raise ValueError('audience_contract_missing')
    labels = {tuple(sorted(set(r['audience_labels']))) for r in rows}
    raw = sorted({v for r in rows for v in r['audience_labels']})
    langs = sorted({language(v) for r in rows for v in r['language'] if v})
    if not langs:
        raise ValueError('language_missing')
    by_name = {v: k for k, v in AUDIENCES.items()}
    status = ('conflict' if len(labels) != 1 or len(raw) > 1 else
              'unsupported' if raw and raw[0] not in by_name else 'matched' if raw else 'unlabeled')
    return dict(app_id=979, content_id=cid, languages=langs, audience_labels=raw,
                audience=by_name[raw[0]] if status == 'matched' else '__unknown__',
                status=status, name=str(rows[0].get('name') or ''),
                source='material_list2.audience_labels:' + APP,
                fetched_at=datetime.now(timezone.utc).isoformat(), rules=VERSION)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def fetch(cid):
    req = Request(URL + '?' + urlencode({'content_id': cid}), headers={'Accept': 'application/json'})
    with build_opener(NoRedirect()).open(req, timeout=15) as response:
        raw = response.read(8 * 1024 * 1024 + 1)
    if len(raw) > 8 * 1024 * 1024:
        raise ValueError('response_too_large')
    return resolve(cid, json.loads(raw))


def path(value=None):
    return Path(value or os.environ.get('FB_FREE_REELS_AUDIENCE_DB', DEFAULT))


def records(ids=None, value=None):
    target = path(value)
    if not target.exists():
        return {}
    with closing(sqlite3.connect(target.resolve().as_uri() + '?mode=ro', uri=True, timeout=3)) as db:
        wanted = None if ids is None else set(map(str, ids))
        return {cid: json.loads(payload) for cid, payload in db.execute('SELECT content_id,payload FROM records')
                if wanted is None or cid in wanted}


def initialize(target):
    target.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(target)) as db:
        db.executescript('''CREATE TABLE IF NOT EXISTS records(content_id TEXT PRIMARY KEY COLLATE BINARY,
            payload TEXT NOT NULL); CREATE TABLE IF NOT EXISTS attempts(content_id TEXT PRIMARY KEY COLLATE BINARY,
            checked_at TEXT NOT NULL, error TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS pending(content_id TEXT PRIMARY KEY COLLATE BINARY,priority INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS metadata(key TEXT PRIMARY KEY,value INTEGER NOT NULL);''')


def discover(reader, value=None, priority=()):
    target=path(value);initialize(target)
    with closing(sqlite3.connect(target)) as db, db:
        def enqueue(ids, rank):
            db.executemany('INSERT INTO pending VALUES(?,?) ON CONFLICT(content_id) '
                           'DO UPDATE SET priority=MAX(priority,excluded.priority)', [(cid,rank) for cid in ids])
        enqueue(priority,100)
        meta=dict(db.execute('SELECT key,value FROM metadata'))
        if 'cursor' not in meta:
            rows=reader.query(["SELECT HEX(JSON_OBJECT('id',id)) FROM kunlunads_dev.ads_drama_info "
                               "WHERE app_id=979 ORDER BY id DESC LIMIT 1"],timeout=30)
            meta['cursor']=int(rows[0]['id']) if rows else 0
            meta['backfill']=meta['cursor']+1
        for key,op,order,rank in [('cursor','>','',10),('backfill','<','DESC',0)]:
            if key=='backfill' and not meta[key]:continue
            rows=reader.query(["SELECT HEX(JSON_OBJECT('id',id,'content_id',content_id)) "
                "FROM kunlunads_dev.ads_drama_info WHERE app_id=979 AND id%s%d "
                "ORDER BY id %s LIMIT 1000" % (op,meta[key],order)],timeout=30)
            enqueue([str(r['content_id']) for r in rows if r.get('content_id')],rank)
            if rows:meta[key]=(max if key=='cursor' else min)(int(r['id']) for r in rows)
            if key=='backfill' and len(rows)<1000:meta[key]=0
        db.executemany('INSERT OR REPLACE INTO metadata VALUES(?,?)',list(meta.items()))
        return dict(db.execute('SELECT content_id,priority FROM pending'))


def recent_missing(reader):
    """Previously unprofiled requested titles need not wait for historical discovery."""
    rows=reader.query(["SELECT HEX(JSON_OBJECT('content_id',drama_id)) "
        "FROM ads_ai.fb_drama_page_assignment_log FORCE INDEX(idx_fb_assignment_page) "
        "WHERE page_id IS NULL AND item_index>0 AND pool_group_id=25 "
        "AND created_at>=UTC_TIMESTAMP()-INTERVAL 1 DAY "
        "GROUP BY drama_id ORDER BY MAX(created_at) DESC LIMIT 2000"],timeout=20)
    return {str(r['content_id']) for r in rows if r.get('content_id')}


def ordered_work(db, ids, priorities, cutoff):
    """Read only the candidate IDs. Discard payloads before making HTTP requests."""
    wanted = sorted(set(ids))
    work = []
    for offset in range(0, len(wanted), 500):
        batch = wanted[offset:offset+500]
        placeholders = ','.join('?' for _ in batch)
        cached = {key: json.loads(payload)['fetched_at'] for key, payload in db.execute(
            'SELECT content_id,payload FROM records WHERE content_id IN ('+placeholders+')', batch)}
        attempts = dict(db.execute('SELECT content_id,checked_at FROM attempts WHERE content_id IN ('+
                                   placeholders+')', batch))
        for cid in batch:
            if cid not in cached or cached[cid] < cutoff:
                work.append((-priorities.get(cid, 0), cid in cached, attempts.get(cid, ''), cid))
    work.sort()
    return len(wanted), [row[-1] for row in work]


def sync(ids, value=None, fetcher=fetch, limit=1000, priorities=None, deadline=None):
    target = path(value)
    initialize(target)
    with closing(sqlite3.connect(target, timeout=10)) as db:
        cutoff = (datetime.now(timezone.utc) - timedelta(hours=24)).isoformat()
        total, pending = ordered_work(db, ids, priorities or {}, cutoff)
        counts = {'discovered': total, 'attempted': 0, 'matched': 0, 'failed': 0}
        with ThreadPoolExecutor(max_workers=4) as workers:
            selected = pending[:limit]
            for offset in range(0, len(selected), 12):
                if deadline is not None and time.monotonic() >= deadline:
                    break
                # Keep only a bounded number of Futures and exception tracebacks alive.
                futures = {workers.submit(fetcher, cid): cid for cid in selected[offset:offset+12]}
                for future in as_completed(futures):
                    cid, error = futures[future], ''
                    counts['attempted'] += 1
                    try:
                        record = future.result()
                        db.execute('INSERT OR REPLACE INTO records VALUES(?,?)', (cid, json.dumps(record, ensure_ascii=False)))
                        db.execute('DELETE FROM pending WHERE content_id=?',(cid,))
                        counts['matched'] += record['status'] == 'matched'
                    except Exception as exc:
                        error = type(exc).__name__
                        counts['failed'] += 1
                    db.execute('INSERT OR REPLACE INTO attempts VALUES(?,?,?)',
                               (cid, datetime.now(timezone.utc).isoformat(), error))
                    db.commit()
        counts['deferred'] = len(pending) - counts['attempted']
        counts['stored'] = db.execute('SELECT COUNT(*) FROM records').fetchone()[0]
        return counts


def main():
    # The timer has a 15-minute deadline. Finish current calls and leave unstarted IDs pending.
    deadline = time.monotonic()+12*60
    parser = argparse.ArgumentParser()
    parser.add_argument('--env', default='/root/drama_material_service/.env')
    parser.add_argument('--db', default=DEFAULT)
    parser.add_argument('--limit', type=int, default=1000)
    parser.add_argument('--priority-only', action='store_true')
    args = parser.parse_args()
    from features.fb_page_portrait.collect import Reader, environment
    reader = Reader(environment(args.env))
    import fcntl
    target=path(args.db);initialize(target)
    with target.with_suffix('.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        # Published relevant IDs are filled first; source IDs are never title-joined.
        home=Path('/mnt/data-disk/fb-page-v2/catalog')
        head=json.loads((home/'current.json').read_bytes())
        raw=gzip.decompress((home/(head['sha256']+'.json.gz')).read_bytes())
        if hashlib.sha256(raw).hexdigest()!=head['sha256']:raise ValueError('catalog_hash_mismatch')
        data=json.loads(raw)
        priority=set(data['warm'].get('979',{}))
        del data,raw
        try:priority.update(recent_missing(reader))
        except Exception as exc:
            print(json.dumps(dict(event='requested_title_discovery_deferred',category=type(exc).__name__)),flush=True)
        priorities={cid:100 for cid in priority}
        if not args.priority_only:
            try:priorities=discover(reader,target,priority)
            except Exception as exc:
                print(json.dumps(dict(event='incremental_discovery_deferred',category=type(exc).__name__)),flush=True)
        print(json.dumps(sync(list(priorities),target,limit=args.limit,priorities=priorities,deadline=deadline)),flush=True)


if __name__ == '__main__':
    main()
