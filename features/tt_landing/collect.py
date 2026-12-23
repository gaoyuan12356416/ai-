"""Incremental, replay-safe projection of the two public TT bridge entry points."""
import argparse
import gzip
import hashlib
import hmac
import ipaddress
import logging
import os
import re
import sqlite3
import subprocess
from contextlib import closing
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from features.social_analytics.tiktok import (POST_DB, AUTO_DB, AUTO_QUEUE_ID_NAMESPACE, campaign_key,
                                            _legacy_sources, _auto_sources, _promotion_sources)
from features.social_analytics.report import ReportError

ROOT = Path('/mnt/data-disk/tt-landing-analytics')
DB = ROOT / 'events.sqlite3'
LOCALES = set('ar cs de el en es fr hi id it ja ko ms pl pt ro ru th tl tr vi zh-hans zh-tw'.split())
EVENTS = set('page_ready guide invalid attempt result continue featured_open featured_list ui_error detail preview save query_submit search_empty'.split())
NAVIGATION = {'nav_hidden', 'nav_stay', 'nav_return'}
EVENTS.update(NAVIGATION)
ARM = re.compile(rb' "tt=([ab]|abc_[abc]|clip1_[ab]):([0-9a-f]{32})" "eo=[^"]*"\s*$')
RESOLVER_VISIT = re.compile(rb' "visit=([0-9a-f]{32})" "eo=[^"]*"\s*$')
CODE = re.compile(r'[A-Za-z0-9]{4}\Z')
CONTENT = re.compile(r'[A-Za-z0-9_-]{10,32}\Z')
RECORD = re.compile(rb'^(\S+) - \S+ \[([^\]]+)\] "(GET|POST) ([^ "\x00-\x1f]+) HTTP/[^"]+" (\d{3}) \S+ "([^"]*)" "([^"]*)"')
DATE = re.compile(rb' \[([^\]]+)\] "')
TARGETS = (b' /tt ', b' /tt?', b' /tt-code ', b' /tt-code?', b' /api/public/tt-code/resolve',
           b' /api/public/tt-landing/event')
FIELDS = ('stamp kind visitor entry source input_type code content status result mode ui country device os '
          'browser traffic referrer rank list_kind list_lang lang_fallback route_key route_queue entry_account reason').split()
SCHEMA = '''
CREATE TABLE IF NOT EXISTS event(
  file_key TEXT, offset INTEGER, stamp TEXT, kind TEXT, visitor TEXT, entry TEXT,
  source TEXT, input_type TEXT, code TEXT, content TEXT, status TEXT, result TEXT,
  mode TEXT, ui TEXT, country TEXT, device TEXT, os TEXT, browser TEXT, traffic TEXT,
  referrer TEXT, rank TEXT, list_kind TEXT, list_lang TEXT, lang_fallback TEXT,
  route_key TEXT, route_queue TEXT, entry_account TEXT, reason TEXT, PRIMARY KEY(file_key,offset)) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS event_time ON event(stamp);
-- Keep the event schema compatible with the EdgeOne replay and old readers.
CREATE TABLE IF NOT EXISTS tt_experiment(name TEXT PRIMARY KEY, start TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS tt_visit(
  file_key TEXT, offset INTEGER, visit TEXT NOT NULL, arm TEXT NOT NULL, PRIMARY KEY(file_key,offset)) WITHOUT ROWID;
CREATE UNIQUE INDEX IF NOT EXISTS tt_assigned ON tt_visit(visit) WHERE arm<>'';
-- One destination can be opened repeatedly. Credit a receipt to one event only.
CREATE TABLE IF NOT EXISTS tt_outbound(
  token TEXT PRIMARY KEY, file_key TEXT NOT NULL, offset INTEGER NOT NULL,
  UNIQUE(file_key,offset)) WITHOUT ROWID;
-- Optional lifecycle observations. They cannot create exits or assign an arm.
CREATE TABLE IF NOT EXISTS tt_navigation(
  token TEXT, kind TEXT, stamp TEXT NOT NULL, PRIMARY KEY(token,kind)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS cursor(file_key TEXT PRIMARY KEY, offset INTEGER NOT NULL,
  first TEXT NOT NULL, last TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS archive(name TEXT PRIMARY KEY, size INTEGER, mtime INTEGER, file_key TEXT);
CREATE TABLE IF NOT EXISTS instrumentation(start TEXT PRIMARY KEY, stop TEXT);
'''


def utc_now():
    return datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


@lru_cache(maxsize=512)
def timestamp(raw):
    return datetime.strptime(raw.decode('ascii'), '%d/%b/%Y:%H:%M:%S %z').astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def line_time(line):
    match = DATE.search(line[:220])
    return timestamp(match[1]) if match else ''


def receipt_time(value):
    parsed = datetime.fromisoformat(str(value).replace('Z','+00:00'))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def database(path=DB):
    db = sqlite3.connect(path, timeout=20)
    # Read-only report workers need no write access to the ledger directory.
    db.execute('PRAGMA journal_mode=DELETE')
    db.executescript(SCHEMA)
    return db


def salt(root):
    path = root / 'visitor-key'
    if not path.exists():
        try:
            with os.fdopen(os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), 'wb') as f:
                f.write(os.urandom(32))
        except FileExistsError:
            pass
    key = path.read_bytes()
    if len(key) != 32:
        raise ValueError('invalid visitor key')
    return key


@lru_cache(maxsize=8192)
def country(addr):
    try:
        if not ipaddress.ip_address(addr).is_global:
            return ''
        data = subprocess.run(['/usr/bin/mmdblookup', '--file', '/usr/share/GeoIP/GeoLite2-Country.mmdb',
                               '--ip', addr, 'country', 'iso_code'], capture_output=True, timeout=2).stdout
        match = re.search(rb'"([A-Z]{2})"', data)
        return match[1].decode() if match else ''
    except (ValueError, OSError, subprocess.TimeoutExpired):
        return ''


def client(ua):
    text = ua.lower()
    os_name = next((label for key, label in [('android','Android'),('iphone','iOS'),('ipad','iOS'),
                   ('windows','Windows'),('mac os','macOS'),('linux','Linux')] if key in text), '')
    device = ('平板' if 'ipad' in text or ('android' in text and 'mobile' not in text)
              else '手机' if 'mobile' in text or os_name == 'iOS' else '电脑' if os_name else '')
    browser = next((label for key, label in [('musical_ly','TikTok'),('bytedance','TikTok'),('tiktok','TikTok'),
                    ('fban','Facebook'),('fbav','Facebook'),('instagram','Instagram'),('edg/','Edge'),
                    ('firefox','Firefox'),('fxios','Firefox'),('samsungbrowser','Samsung Internet'),
                    ('; wv','Android WebView'),('crios','Chrome'),('chrome','Chrome'),('safari','Safari')] if key in text), '')
    traffic = ('机器人或工具' if re.search(r'bot\b|crawler|spider|preview|curl/|wget/|python-|headless|monitor|uptime|httpclient', text)
               else '浏览器' if browser else '未识别')
    return device, os_name, browser, traffic


def referral(raw):
    host = urlsplit(raw).hostname or ''
    for suffix, label in (('tiktok.com','TikTok'), ('douyin.com','抖音'), ('facebook.com','Facebook'),
                          ('fb.com','Facebook'), ('instagram.com','Instagram'), ('t.co','X'), ('x.com','X'),
                          ('youtube.com','YouTube'), ('yingliangads.com','本站')):
        if host == suffix or host.endswith('.' + suffix):
            return label
    if re.fullmatch(r'(?:www\.)?google\.[a-z.]+', host):
        return 'Google'
    return '其他外站' if host else '直接或未提供'


def route_index(path):
    with closing(sqlite3.connect(Path(path).resolve().as_uri() + '?mode=ro', uri=True, timeout=5)) as db:
        # A recycled code can identify its current reservation only after the recycling timestamp.
        recycled = dict(db.execute('SELECT code,MAX(recycled_at) FROM tt_post_code_recycle_audit GROUP BY code'))
    routes, posts = _legacy_sources(path)
    confirmed = {}
    for tasks, offset in ((posts, 0), (_auto_sources(AUTO_DB), AUTO_QUEUE_ID_NAMESPACE),
                          (_promotion_sources({}), AUTO_QUEUE_ID_NAMESPACE)):
        for task in tasks:
            if task['confirmed_at'] and task['publish_id']:
                identity = (task['id'] + offset, task['content_id'])
                confirmed.setdefault(identity, set()).add((task['publish_id'], task['confirmed_at']))
    index = {}
    for queue, row in routes.items():
        code, cid = row['code'], row['content_id']
        receipts = confirmed.get((queue,cid), set())
        if len(receipts) == 1 and row['af_c_id'] and row['af_c_id'] != '0001' and row['c'] and row['created_at']:
            published = next(iter(receipts))[1]
            start = max(receipt_time(value) for value in (row['created_at'],recycled.get(code),published) if value)
            index[code] = (str(queue), cid, campaign_key(row['af_c_id'],row['c']), start)
    return index


def project(line, key, routes):
    match = RECORD.match(line)
    if not match:
        return None
    addr, raw_time, method, target, status, ref, agent = match.groups()
    stamp = timestamp(raw_time)
    url = urlsplit(target.decode('ascii', 'replace'))
    query = parse_qs(url.query, max_num_fields=50)
    def param(name):
        values = query.get(name, [])
        return values[0] if len(values) == 1 else ''
    row = dict.fromkeys(FIELDS, '')
    status = status.decode()
    if url.path in ('/tt', '/tt-code') and method == b'GET':
        row.update(kind='page', entry=url.path, referrer=referral(ref.decode('ascii', 'replace')))
        tag = param('af_adset_id')
        row['entry_account'] = tag if re.fullmatch(r'@?[A-Za-z0-9_.-]{1,48}', tag) else ''
    elif url.path == '/api/public/tt-code/resolve' and method == b'GET':
        row.update(kind='resolve', source=param('source'), raw=param('query'))
    elif url.path == '/api/public/tt-landing/event' and method == b'POST' and status == '204' and param('event') in EVENTS:
        row.update(kind=param('event'), source=param('source'), raw=param('q'),
                   entry_account=param('account') if re.fullmatch(r'@?[A-Za-z0-9_.-]{1,48}',param('account')) else '',
                   reason=param('reason') if re.fullmatch(r'timeout|network|[45]\d{2}',param('reason')) else '',
                   entry=param('entry') if param('entry') in ('/tt','/tt-code') else '',
                   ui=param('ui') if param('ui') in LOCALES else '',
                   content=param('cid') if CONTENT.fullmatch(param('cid')) else '',
                   mode=param('mode') if param('mode') in ('code_exact','published_clone','generic_fallback') else '',
                   rank=param('rank') if re.fullmatch(r'[1-9][0-9]{0,5}', param('rank')) else '',
                   list_kind=param('list') if param('list') in ('dynamic','fallback') else '',
                   list_lang=param('lang') if re.fullmatch(r'[a-z]{2,3}(?:-[a-z0-9]{2,8})?', param('lang')) else '',
                   lang_fallback=param('fallback') if param('fallback') in ('true','false') else '')
    else:
        return None
    # Assignment is only accepted from the origin's log suffix, never a URL override.
    if row['kind'] == 'page':
        marker = ARM.search(line)
        if marker:
            row.update(arm=marker[1].decode(), visit=marker[2].decode())
    elif row['kind'] == 'resolve':
        marker = RESOLVER_VISIT.search(line)
        if marker:
            row['visit'] = marker[1].decode()
    elif re.fullmatch(r'[0-9a-f]{32}', param('visit')):
        row['visit'] = param('visit')
    if row['source'] not in ('Search', 'Featured'):
        row['source'] = ''
    raw = row.pop('raw', '')
    if CODE.fullmatch(raw):
        row.update(input_type='code', code=raw.upper())
    elif CONTENT.fullmatch(raw):
        row.update(input_type='content_id')
        if not row['content']:
            row['content'] = raw
    elif row['kind'] in ('resolve','invalid','attempt'):
        row['input_type'] = 'invalid'
    if ((row['kind'] in ('continue','featured_open') or row['kind'] in NAVIGATION) and row.get('visit') and row['mode']
            and row['content'] and row['source'] and param('tl')):
        raw_key = '|'.join(row[k] for k in ('visit','source','mode','code','content'))
        token = hashlib.sha256(raw_key.encode('ascii')).hexdigest()[:24]
        if param('tl') == token:
            row['outbound_token'] = token
    if row['kind'] in ('page','resolve'):
        row['status'] = status
        row['result'] = ('成功' if status in ('200','304') else '未找到' if status == '404' else
                         '限流' if status == '429' else '请求取消' if status == '499' else '其他错误')
    addr = addr.decode('ascii', 'replace')
    row['device'], row['os'], row['browser'], row['traffic'] = client(agent.decode('utf-8','replace'))
    row.update(stamp=stamp, country=country(addr), visitor=hmac.new(key, stamp[:10].encode() + b'|' +
               addr.encode() + b'|' + agent, hashlib.sha256).hexdigest()[:32])
    attach_route(row, routes)
    return row


def attach_route(row, routes):
    route = routes.get(row['code'])
    exact = ((row['kind'] == 'resolve' and row['status'] == '200') or
             (row['kind'] in ('result','continue') and row['mode'] == 'code_exact' and row['content']))
    if route and exact and route[3] <= row['stamp'] and (not row['content'] or row['content'] == route[1]):
        row.update(route_queue=route[0], content=route[1], route_key=route[2])


def recover_routes(db, routes):
    pending = db.execute("""SELECT file_key,offset,kind,status,stamp,code,content,mode FROM event
        WHERE route_key='' AND code<>'' AND ((kind='resolve' AND status='200')
        OR (kind IN ('result','continue') AND mode='code_exact'))""")
    columns = [c[0] for c in pending.description]
    updates = []
    for raw in pending:
        row = dict(zip(columns,raw))
        attach_route(row,routes)
        if row.get('route_key'):
            updates.append((row['route_queue'],row['route_key'],row['content'],row['file_key'],row['offset']))
    with db:
        db.executemany("UPDATE event SET route_queue=?,route_key=?,content=? WHERE file_key=? AND offset=? AND route_key=''",updates)


def ingest(db, path, key, routes):
    stat = path.stat()
    compressed = path.suffix == '.gz'
    if compressed and db.execute('SELECT 1 FROM archive WHERE name=? AND size=? AND mtime=?',
                                 (path.name, stat.st_size, stat.st_mtime_ns)).fetchone():
        return
    with (gzip.open(path,'rb') if compressed else path.open('rb')) as stream:
        first_line = stream.readline()
        if not first_line.endswith(b'\n'):
            return
        file_key = hashlib.sha256(first_line).hexdigest()
        first = line_time(first_line)
        cursor = db.execute('SELECT offset,last FROM cursor WHERE file_key=?',(file_key,)).fetchone()
        offset, last = cursor or (0, first)
        stream.seek(offset)
        while True:
            lines = stream.readlines(4 * 1024 * 1024)
            if not lines:
                break
            pending = not lines[-1].endswith(b'\n')
            if pending:
                lines.pop()
            batch, visits, abc, clip, exits, navigation = [], [], [], [], [], []
            for line in lines:
                if any(token in line for token in TARGETS):
                    try:
                        event = project(line, key, routes)
                    except (UnicodeError, ValueError):
                        event = None
                    if event and event['kind'] in NAVIGATION:
                        if event.get('outbound_token') and event['traffic']!='机器人或工具':
                            navigation.append((event['outbound_token'],event['kind'],event['stamp']))
                    elif event:
                        from .edgeone import identity
                        event_key,event_offset = identity(line,file_key,offset)
                        batch.append((event_key,event_offset,*(event[k] for k in FIELDS)))
                        if event.get('visit'):
                            visits.append((event_key,event_offset,event['visit'],event.get('arm','')))
                            if event.get('outbound_token'):
                                exits.append((event['outbound_token'], event_key, event_offset))
                            if event.get('arm','').startswith('abc_'):
                                abc.append(event['stamp'])
                            elif event.get('arm','').startswith('clip1_'):
                                clip.append(event['stamp'])
                offset += len(line)
            if lines:
                last = line_time(lines[-1]) or last
                with db:
                    db.executemany('INSERT OR IGNORE INTO event VALUES (' + ','.join('?' for _ in range(len(FIELDS)+2))+')', batch)
                    db.executemany('INSERT OR IGNORE INTO tt_visit VALUES (?,?,?,?)', visits)
                    db.executemany('INSERT OR IGNORE INTO tt_outbound VALUES (?,?,?)', exits)
                    db.executemany('INSERT OR IGNORE INTO tt_navigation VALUES (?,?,?)', navigation)
                    if abc:
                        db.execute("""INSERT INTO tt_experiment VALUES ('tt-detail-abc-v1',?)
                                      ON CONFLICT(name) DO UPDATE SET start=excluded.start
                                      WHERE excluded.start<tt_experiment.start""",(min(abc),))
                    if clip:
                        db.execute("""INSERT INTO tt_experiment VALUES ('tt-clip-v1',?)
                                      ON CONFLICT(name) DO UPDATE SET start=excluded.start
                                      WHERE excluded.start<tt_experiment.start""",(min(clip),))
                    db.execute('INSERT OR REPLACE INTO cursor VALUES (?,?,?,?)',(file_key,offset,first,last))
            if pending:
                break
    if compressed:
        with db:
            db.execute('INSERT OR REPLACE INTO archive VALUES (?,?,?,?)',(path.name,stat.st_size,stat.st_mtime_ns,file_key))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=['collect','enable','disable'])
    args = parser.parse_args()
    ROOT.mkdir(parents=True, exist_ok=True)
    with closing(database()) as db:
        if args.action == 'collect':
            log = Path('/var/log/nginx')
            try:
                routes = route_index(POST_DB)
            except (OSError, sqlite3.Error, ValueError, ReportError) as error:
                logging.warning('TT route evidence pending (%s); retaining site events for reconciliation',type(error).__name__)
                routes = {}
            key = salt(ROOT)
            for path in sorted(log.glob('access.log-????????.gz')) + [log/'access.log']:
                ingest(db, path, key, routes)
            from .edgeone import import_pages
            import_pages(db,key,routes)
            if routes:
                recover_routes(db, routes)
        elif args.action == 'enable':
            with db:
                if not db.execute('SELECT 1 FROM instrumentation WHERE stop IS NULL').fetchone():
                    db.execute('INSERT INTO instrumentation(start) VALUES (?)',(utc_now(),))
        else:
            with db:
                db.execute('UPDATE instrumentation SET stop=? WHERE stop IS NULL',(utc_now(),))


if __name__ == '__main__':
    main()
