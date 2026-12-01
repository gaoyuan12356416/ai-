"""Own-product FreeReels audience cache. No publishing API or ad queue writes."""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import closing
from datetime import datetime, timezone, timedelta
import json
import os
from pathlib import Path
import sqlite3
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


def sync(ids, value=None, fetcher=fetch, limit=1000):
    target = path(value)
    target.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(target, timeout=10)) as db:
        db.executescript('''CREATE TABLE IF NOT EXISTS records(content_id TEXT PRIMARY KEY COLLATE BINARY,
            payload TEXT NOT NULL); CREATE TABLE IF NOT EXISTS attempts(content_id TEXT PRIMARY KEY COLLATE BINARY,
            checked_at TEXT NOT NULL, error TEXT NOT NULL);''')
        cached = records(value=target)
        cutoff = (datetime.now(timezone.utc) - timedelta(hours=24)).isoformat()
        pending = [cid for cid in sorted(set(ids)) if cid not in cached or cached[cid]['fetched_at'] < cutoff]
        # Missing entries first. An individual failed fetch never blocks others.
        pending.sort(key=lambda cid: (cid in cached, cached.get(cid, {}).get('fetched_at', ''), cid))
        counts = {'discovered': len(set(ids)), 'attempted': min(limit, len(pending)), 'matched': 0, 'failed': 0}
        with ThreadPoolExecutor(max_workers=4) as workers:
            futures = {workers.submit(fetcher, cid): cid for cid in pending[:limit]}
            for future in as_completed(futures):
                cid, error = futures[future], ''
                try:
                    record = future.result()
                    db.execute('INSERT OR REPLACE INTO records VALUES(?,?)', (cid, json.dumps(record, ensure_ascii=False)))
                    counts['matched'] += record['status'] == 'matched'
                except Exception as exc:
                    error = type(exc).__name__
                    counts['failed'] += 1
                db.execute('INSERT OR REPLACE INTO attempts VALUES(?,?,?)',
                           (cid, datetime.now(timezone.utc).isoformat(), error))
                db.commit()
        counts['stored'] = db.execute('SELECT COUNT(*) FROM records').fetchone()[0]
        return counts


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--env', default='/root/drama_material_service/.env')
    parser.add_argument('--db', default=DEFAULT)
    parser.add_argument('--limit', type=int, default=1000)
    args = parser.parse_args()
    from features.fb_page_portrait.collect import Reader, environment
    reader = Reader(environment(args.env))
    # Existing bounded SQL FIFO, exact app/content index; no cross-product ID inference.
    rows = reader.query(["SELECT DISTINCT HEX(JSON_OBJECT('content_id',content_id)) "
                         "FROM kunlunads_dev.ads_drama_info FORCE INDEX(ac) "
                         "WHERE app_id=979 AND content_id<>'' LIMIT 20001"], timeout=30)
    if len(rows) >= 20001:
        raise ValueError('freereels_discovery_overflow')
    print(json.dumps(sync([str(r['content_id']) for r in rows], args.db, limit=args.limit)), flush=True)


if __name__ == '__main__':
    main()
