"""Authenticated EdgeOne log receiver and replay-safe page projection.

Only TT paths are retained. Existing origin events and edge HTML logs share
the provider RequestID, so cache misses are not counted twice.
"""
import gzip
import hashlib
import hmac
import io
import ipaddress
import json
import logging
import os
import re
import sqlite3
import time
from contextlib import closing
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

ROOT = Path('/mnt/data-disk/tt-landing-analytics')
CONFIG = ROOT / 'edgeone-private.json'
SPOOL = ROOT / 'edgeone.sqlite3'
INGEST_PATH = '/__edgeone_log_ingest'
PROBE_PATH = '/__edgeone_canary'
HOST = 'ai.yingliangads.com'
MARKER = re.compile(rb' "eo=([A-Za-z0-9_-]{6,96})"\s*$')
MAX_BODY = 32 * 1024 * 1024
MAX_EXPANDED = 128 * 1024 * 1024
SCHEMA = '''
CREATE TABLE IF NOT EXISTS edge_request(
 id TEXT PRIMARY KEY, stamp TEXT NOT NULL, path TEXT NOT NULL,
 method TEXT NOT NULL, status INTEGER NOT NULL, body_bytes INTEGER,
 wire_bytes INTEGER, page_line BLOB, projected INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS edge_pending ON edge_request(projected) WHERE page_line IS NOT NULL;
CREATE TABLE IF NOT EXISTS delivery(key TEXT PRIMARY KEY,value TEXT NOT NULL);
'''


def now():
    return datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def connect(path=SPOOL):
    db = sqlite3.connect(path, timeout=15)
    db.execute('PRAGMA journal_mode=WAL')
    db.executescript(SCHEMA)
    os.chmod(path, 0o600)
    return db


def authorize(target, config, clock=None):
    q = parse_qs(target.query, max_num_fields=12)
    if any(len(q.get(k, [])) != 1 for k in ('access_key', 'auth_key')):
        return False
    if not hmac.compare_digest(q['access_key'][0], config['access_id']):
        return False
    parts = q['auth_key'][0].split('-')
    if len(parts) != 3 or not parts[0].isdigit() or not re.fullmatch(r'[A-Za-z0-9_]{1,96}', parts[1]):
        return False
    if abs((time.time() if clock is None else clock) - int(parts[0])) > 300:
        return False
    signed = '-'.join((target.path, parts[0], parts[1], config['access_key']))
    return hmac.compare_digest(hashlib.md5(signed.encode()).hexdigest(), parts[2])


def nginx_escape(value):
    return b''.join(bytes([b]) if 32 <= b < 127 and b not in (34, 92)
                    else ('\\x%02X' % b).encode() for b in str(value).encode('utf8'))


def tt_path(path):
    return path in ('/tt', '/tt-code', '/tt-drama-search.js', '/tt-drama-code-search.js') or path.startswith(
        ('/tt-discovery-assets/', '/tt-drama-code-assets/', '/tt-featured-covers/',
         '/api/public/tt-discovery/', '/api/public/tt-code/', '/api/public/tt-drama/', '/api/public/tt-landing/'))


def normalize(row):
    if row.get('RequestHost') != HOST or row.get('EdgeFunctionSubrequest') in (1, '1'):
        return None
    path = row.get('RequestUrl', '')
    if not isinstance(path, str) or not tt_path(path):
        return None
    rid = str(row.get('RequestID', ''))
    if not re.fullmatch(r'[A-Za-z0-9_-]{6,96}', rid):
        raise ValueError('invalid request identifier')
    at = datetime.fromisoformat(row['RequestTime'].replace('Z', '+00:00'))
    if at.tzinfo is None:
        raise ValueError('missing request timezone')
    at = at.astimezone(timezone.utc)
    stamp = at.strftime('%Y-%m-%dT%H:%M:%SZ')
    status = int(row['EdgeResponseStatusCode'])
    method = str(row['RequestMethod'])
    body = row.get('EdgeResponseBodyBytes')
    wire = row.get('EdgeResponseBytes')
    body = int(body) if str(body).isdigit() else None
    wire = int(wire) if str(wire).isdigit() else None
    line = None
    if path in ('/tt', '/tt-code') and method == 'GET':
        ip = str(ipaddress.ip_address(row['ClientIP']))
        query = row.get('RequestUrlQueryString', '')
        target = path + ('?' + query.lstrip('?') if query and query != '-' else '')
        if any(ord(c) < 33 or c == '"' for c in target):
            raise ValueError('invalid raw request target')
        line = (ip.encode() + b' - - [' + at.strftime('%d/%b/%Y:%H:%M:%S +0000').encode()
                + b'] "GET ' + target.encode('ascii') + b' HTTP/1.1" ' + str(status).encode()
                + b' ' + str(body or 0).encode() + b' "' + nginx_escape(row.get('RequestReferer', '-'))
                + b'" "' + nginx_escape(row.get('RequestUA', '-')) + b'" "-" "eo=' + rid.encode() + b'"\n')
    return (rid, stamp, path, method, status, body, wire, line)


def store_rows(rows, path=SPOOL):
    if not isinstance(rows, list):
        rows = [rows]
    records = []
    invalid = 0
    latest = ''
    for row in rows:
        if not isinstance(row, dict):
            invalid += 1
            continue
        if row.get('RequestHost') == HOST:
            value = str(row.get('RequestTime', ''))
            if re.fullmatch(r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ', value):
                latest = max(latest, value)
        try:
            record = normalize(row)
            if record:
                records.append(record)
        except (KeyError, ValueError, TypeError, UnicodeError):
            invalid += 1
    with closing(connect(path)) as db, db:
        before = db.total_changes
        db.executemany('INSERT OR IGNORE INTO edge_request(id,stamp,path,method,status,body_bytes,wire_bytes,page_line) '
                       'VALUES (?,?,?,?,?,?,?,?)', records)
        added = db.total_changes - before
        db.execute("INSERT OR REPLACE INTO delivery VALUES ('last_received',?)", (now(),))
        if latest:
            db.execute("INSERT INTO delivery VALUES ('latest_request',?) ON CONFLICT(key) DO UPDATE SET value=MAX(value,excluded.value)", (latest,))
        if invalid:
            db.execute("INSERT INTO delivery VALUES ('invalid_rows',?) ON CONFLICT(key) DO UPDATE SET value=CAST(value AS INTEGER)+CAST(excluded.value AS INTEGER)", (str(invalid),))
    return dict(received=len(rows), retained=len(records), added=added, invalid=invalid)


def decode_batch(body):
    """Accept both documented HTTP delivery formats: JSON array and JSON Lines."""
    try:
        return json.loads(body)
    except json.JSONDecodeError:
        return [json.loads(line) for line in body.splitlines() if line.strip()]


def identity(line, file_key, offset):
    marker = MARKER.search(line)
    # Only page events are supplied from the edge; dynamic business events keep
    # their existing origin evidence and keys.
    request = line.split(b'"', 2)
    path = request[1].split(b' ', 2)[1].split(b'?', 1)[0] if len(request) > 1 else b''
    if marker and path in (b'/tt', b'/tt-code'):
        return 'eo:' + marker[1].decode(), 0
    return file_key, offset


def import_pages(db, key, routes, spool=SPOOL):
    if not spool.is_file():
        return 0
    from .collect import FIELDS, project
    total = 0
    with closing(connect(spool)) as source:
        while True:
            rows = source.execute('SELECT id,page_line FROM edge_request WHERE projected=0 AND page_line IS NOT NULL LIMIT 1000').fetchall()
            if not rows:
                break
            events = []
            for rid, line in rows:
                event = project(line, key, routes)
                if event:
                    events.append(('eo:' + rid, 0, *(event[k] for k in FIELDS)))
            with db:
                db.executemany('INSERT INTO event VALUES (' + ','.join('?' for _ in range(len(FIELDS) + 2)) + ') '
                               'ON CONFLICT(file_key,offset) DO UPDATE SET ' + ','.join(k + '=excluded.' + k for k in FIELDS), events)
                delivery = dict(source.execute('SELECT key,value FROM delivery'))
                db.execute('CREATE TABLE IF NOT EXISTS edge_delivery(key TEXT PRIMARY KEY,value TEXT NOT NULL)')
                db.executemany('INSERT OR REPLACE INTO edge_delivery VALUES (?,?)', delivery.items())
            # A crash between databases replays the same RequestID safely.
            with source:
                source.executemany('UPDATE edge_request SET projected=1 WHERE id=?', [(r[0],) for r in rows])
            total += len(events)
        with db:
            db.execute('CREATE TABLE IF NOT EXISTS edge_delivery(key TEXT PRIMARY KEY,value TEXT NOT NULL)')
            db.executemany('INSERT OR REPLACE INTO edge_delivery VALUES (?,?)', source.execute('SELECT key,value FROM delivery'))
    return total


class Handler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(25)

    def do_POST(self):
        code, result = 500, {'error': 'unavailable'}
        try:
            target = urlsplit(self.path)
            config = json.loads(CONFIG.read_text())
            if target.path not in (INGEST_PATH, PROBE_PATH):
                code, result = 404, {'error': 'not_found'}
            elif target.path == PROBE_PATH and not config.get('canary_enabled'):
                code, result = 404, {'error': 'not_found'}
            elif not authorize(target, config):
                code, result = 403, {'error': 'forbidden'}
            else:
                length = int(self.headers.get('Content-Length', '0'))
                if not 0 <= length <= MAX_BODY:
                    raise ValueError('body_size')
                body = self.rfile.read(length)
                if len(body) != length:
                    raise ValueError('incomplete_body')
                if target.path == PROBE_PATH:
                    delay = min(150, max(0, int(self.headers.get('X-Probe-Delay', '0'))))
                    time.sleep(delay)
                    code, result = 200, dict(delay=delay, bytes=len(body), sha256=hashlib.sha256(body).hexdigest(),
                        client=self.headers.get('X-Real-IP'), eo_id=self.headers.get('EO-LOG-UUID'),
                        cookie_ok=self.headers.get('Cookie') == 'cdn_probe=synthetic',
                        authorization_ok=self.headers.get('Authorization') == 'Bearer synthetic-cdn-probe')
                else:
                    if self.headers.get('Content-Encoding') == 'gzip':
                        with gzip.GzipFile(fileobj=io.BytesIO(body)) as stream:
                            body = stream.read(MAX_EXPANDED + 1)
                        if len(body) > MAX_EXPANDED:
                            raise ValueError('expanded_body_size')
                    stats = store_rows(decode_batch(body))
                    logging.info('EdgeOne delivery received=%s retained=%s added=%s invalid=%s',
                                 stats['received'], stats['retained'], stats['added'], stats['invalid'])
                    if stats['invalid']:
                        logging.warning('EdgeOne batch contained %s invalid rows', stats['invalid'])
                    code, result = 200, dict(respCode=0, respMsg='ok', **stats)
        except (ValueError, TypeError, UnicodeError, gzip.BadGzipFile, EOFError) as exc:
            logging.warning('EdgeOne receiver rejected payload: %s', type(exc).__name__)
            code, result = 400, {'error': 'invalid_request'}
        except Exception:
            logging.exception('EdgeOne log receiver unavailable')
        if code == 403:
            logging.warning('EdgeOne receiver rejected unauthenticated delivery')
        encoded = json.dumps(result, separators=(',', ':')).encode()
        self.send_response(code)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(encoded)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        try:
            self.wfile.write(encoded)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def log_message(self, *args):
        pass  # URL signatures and request headers must not enter logs.


if __name__ == '__main__':
    os.umask(0o077)
    logging.basicConfig(level=logging.INFO, format='%(levelname)s %(message)s')
    ThreadingHTTPServer(('127.0.0.1', 18948), Handler).serve_forever()
