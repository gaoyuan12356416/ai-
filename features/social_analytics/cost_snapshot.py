"""Read publication sizes and X write fees into an atomic, non-secret sidecar."""
import argparse
import hashlib
import http.client
import json
import os
import re
import sqlite3
import tempfile
import time
from collections import defaultdict
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from .publishing_costs import DEFAULT_PATH, PRICING, content_version, micros

URL = re.compile(r'(?:https?://|www\.)|\b(?:[a-z0-9-]+\.)+(?:com|net|org|io|co|tv|app|ai)(?:[/\s]|$)', re.I)
SOURCES = {
    'x': '/var/lib/x-post-automation/accounts.sqlite3',
    'x_tag': '/mnt/data-disk/x-tag-publisher/posts.sqlite3',
    'youtube': '/root/drama_material_service/data/drama_material_jobs.sqlite3',
    'facebook': '/mnt/data-disk/fb-auto-post-publisher/fb-auto-post.sqlite3',
    'tiktok': '/mnt/data-disk/tt-post-publisher/tt-post.sqlite3',
    'tiktok_auto': '/mnt/data-disk/tt-auto-post-publisher/tt-auto-post.sqlite3',
    'tiktok_promotion': '/mnt/data-disk/tt-promotion/promotion.sqlite3',
}


@contextmanager
def read_db(path):
    db = sqlite3.connect(Path(path).resolve().as_uri() + '?mode=ro', uri=True, timeout=3)
    db.row_factory = sqlite3.Row
    db.execute('PRAGMA query_only=ON')
    deadline = time.monotonic() + 30
    db.set_progress_handler(lambda: int(time.monotonic() > deadline), 10000)
    try:
        db.execute('BEGIN')
        yield db
    finally:
        db.close()


def positive_size(value):
    return value if type(value) is int and value > 0 else None


def post_fee(text):
    if text is None or not isinstance(text, str) or not text.strip():
        return None
    return micros(PRICING['x_usd']['post_with_url' if URL.search(text) else 'post_without_url'])


def collect(paths=None):
    records, conflicts, errors, relays = {}, set(), {}, defaultdict(dict)

    def put(key, api, size):
        value = {'api_microusd': api, 'traffic_bytes': size}
        if key in records and records[key] != value:
            conflicts.add(key)
        else:
            records[key] = value

    for source, path in (paths or SOURCES).items():
        # A local source failure never stops the other platforms or publishing.
        pending, pending_relays = [], []
        try:
            with read_db(path) as db:
                if source in ('x', 'x_tag'):
                    rows = db.execute('''SELECT l.x_post_id,l.post_text,q.preflight_size,q.account_id,
                        r.source_post_id,r.status AS relay_status,r.unknown_outcome AS relay_unknown,
                        q.delivery_mode
                        FROM x_post_publish_log l JOIN x_post_queue q ON q.id=l.queue_id
                        LEFT JOIN x_post_repost_ledger r ON r.queue_id=q.id
                        WHERE l.status='published' AND q.status='published' AND l.unknown_outcome=0''')
                    for row in rows:
                        size, api = positive_size(row['preflight_size']), post_fee(row['post_text'])
                        if row['relay_status'] is not None:
                            if row['relay_status'] == 'reposted' and not row['relay_unknown'] and row['source_post_id']:
                                pending_relays.append((str(row['source_post_id']), str(row['account_id']), api, size))
                        elif row['delivery_mode'] != 'premium_relay_repost' and row['x_post_id']:
                            pending.append(('x:post:' + row['x_post_id'], api, size))
                elif source == 'youtube':
                    for row in db.execute("SELECT video_id,source_size FROM drama_youtube_publish WHERE video_state='published' AND unknown_outcome=0 AND video_id<>''"):
                        pending.append(('youtube:' + row['video_id'], None, positive_size(row['source_size'])))
                elif source.startswith('tiktok'):
                    table = 'tt_post_queue' if source == 'tiktok' else 'tt_auto_task'
                    for row in db.execute("SELECT publish_id,prepared_output_size FROM " + table + " WHERE status='published' AND unknown_outcome=0 AND publish_id<>''"):
                        pending.append(('tiktok:post:' + row['publish_id'], None, positive_size(row['prepared_output_size'])))
                elif source == 'facebook':
                    for table, size_field in [('fb_auto_task', 'prepared_size_bytes'), ('fb_video_task', 'prepared_json')]:
                        for row in db.execute('SELECT page_id,graph_post_id,' + size_field + ' FROM ' + table + " WHERE status='published' AND unknown_outcome=0 AND graph_post_id<>''"):
                            post = str(row['graph_post_id'])
                            page = str(row['page_id'])
                            if '_' in post:
                                post_page, post = post.split('_', 1)
                                if post_page != page:
                                    continue
                            size = row[size_field]
                            if size_field == 'prepared_json':
                                try:
                                    prepared = json.loads(size or '{}')
                                    size = prepared.get('size_bytes') or prepared.get('output_size') or prepared.get('size')
                                except (ValueError, TypeError, AttributeError):
                                    size = None
                            pending.append(('facebook:post:' + page + ':' + post, None, positive_size(size)))
            for item in pending:
                put(*item)
            for source_id, target, api, size in pending_relays:
                previous = relays[source_id].get(target)
                if previous is not None and previous != (api, size):
                    conflicts.add('x:repost:' + target + ':' + source_id)
                relays[source_id][target] = (api, size)
        except (OSError, sqlite3.Error, ValueError, TypeError):
            errors[source] = '发布体积/接口费读取失败'

    # One relay upload/original Post may serve multiple target accounts.
    # Divide its fee/bytes once, never charge the source once per target.
    for source_id, targets in relays.items():
        fees = {v[0] for v in targets.values() if v[0] is not None}
        sizes = {v[1] for v in targets.values() if v[1] is not None}
        # An original counted separately already owns its upload and Post fee.
        original = records.get('x:post:' + source_id)
        fee = 0 if original else next(iter(fees)) if len(fees) == 1 else None
        size = 0 if original else next(iter(sizes)) if len(sizes) == 1 else None
        for index, target in enumerate(sorted(targets)):
            share = lambda total: None if total is None else total // len(targets) + int(index < total % len(targets))
            amount = share(fee)
            put('x:repost:' + target + ':' + source_id,
                amount + micros(PRICING['x_usd']['repost']) if amount is not None else None, share(size))
    for key in conflicts:
        records.pop(key, None)
    if conflicts:
        errors['conflicts'] = '%s 个发布记录费用信息冲突' % len(conflicts)
    return {'schema': 1, 'version': content_version(records, errors), 'records': records,
            'errors': errors, 'pricing': PRICING, 'generated_at': datetime.now(timezone.utc).isoformat()}


def write_snapshot(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o750)
    temp = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent, delete=False) as stream:
            temp = stream.name
            json.dump(value, stream, ensure_ascii=False, separators=(',', ':'))
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temp, 0o640)
        os.replace(temp, path)
    finally:
        if temp and os.path.exists(temp):
            os.unlink(temp)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', default=DEFAULT_PATH)
    args = parser.parse_args()
    result = collect()
    write_snapshot(args.output, result)
    status = {'version': result['version'], 'records': len(result['records']), 'errors': result['errors']}
    if os.environ.get('OFFLOAD_INTERNAL_TOKEN'):
        try:
            status['mirror'] = mirror(args.output, int(os.environ.get('OFFLOAD_FORWARD_PORT', '19961')),
                                      os.environ['OFFLOAD_INTERNAL_TOKEN'])
        except Exception as error:
            status['mirror'] = {'ok': False, 'error': type(error).__name__}
    print(json.dumps(status))


def mirror(path, port, token):
    raw = Path(path).read_bytes()
    connection = http.client.HTTPConnection('127.0.0.1', port, timeout=45)
    try:
        connection.request('POST', '/v1/publishing-cost', raw, {
            'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json',
            'X-Snapshot-SHA256': hashlib.sha256(raw).hexdigest()})
        response = connection.getresponse()
        value = json.loads(response.read(65536))
        if response.status != 200 or value.get('version') != json.loads(raw)['version']:
            raise RuntimeError('cost_mirror_failed')
        return value
    finally:
        connection.close()


if __name__ == '__main__':
    main()
