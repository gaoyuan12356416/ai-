"""One durable claim for each partner operation; never replay an uncertain upstream write."""
import hashlib
import json
import os
import re
import sqlite3
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit

from features.moboreels_library.media_sources import profile_link


def digest(*fields):
    return hashlib.sha256(json.dumps(fields, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()


def account_key(platform, link):
    link = profile_link(platform, link)
    u = urlsplit(link)
    # www/mobile aliases and trailing slashes refer to the same public profile.
    path = u.path if platform == 2 and u.path.startswith('/channel/') else u.path.lower()
    return digest('account', platform, path)


def good_url(url):
    u = urlsplit(url)
    host = (u.hostname or '').lower()
    return (u.scheme == 'https' and (host == 'moboreels.com' or host.endswith('.moboreels.com'))
            and u.port in (None, 443) and not u.username and not u.password and u.path
            and all(32 < ord(c) < 127 for c in url) and '\\' not in url)


def verified_data(kind, payload, reply):
    if reply.get('code') != 200 or not isinstance(reply.get('data'), dict):
        raise ValueError('unconfirmed')
    data = reply['data']
    if int(data['project_type']) != 2:
        raise ValueError('wrong project')
    if kind == 'getcodeinfo':
        if (str(data['story_id']) != payload['story_id'] or
                not re.fullmatch('[a-zA-Z0-9]{4,6}', data['koc_code']) or
                not all(good_url(data[k]) for k in ('deep_link', 'home_link'))):
            raise ValueError('unverified promotion')
        keys = ('story_id', 'project_type', 'koc_code', 'deep_link', 'home_link')
    else:
        pt = payload['platform_type']
        if (not str(data['id']).isdigit() or int(data['id']) < 1 or int(data['platform_type']) != pt or
                data['nickname'] != payload['nickname'] or
                account_key(pt, data['platform_link']) != account_key(pt, payload['platform_link'])):
            raise ValueError('unverified registration')
        keys = ('id', 'project_type', 'platform_type', 'platform_name', 'nickname', 'platform_link', 'create_time')
    return {k: data[k] for k in keys if k in data}


class Ledger:
    def __init__(self, directory, institution, existing=(), online_operator=False):
        self.directory = Path(directory)
        self.scope = digest('socialkite-v1', institution)
        self.existing = set(existing)
        self.path = self.directory / 'operations.sqlite3'
        if online_operator:
            if not self.path.is_file():
                raise FileNotFoundError('Existing ledger required')
            return
        with self.db() as c:
            c.execute('PRAGMA journal_mode=WAL')
            c.executescript("""
                CREATE TABLE IF NOT EXISTS operations(
                  reqid TEXT PRIMARY KEY, scope TEXT, op_key TEXT, kind TEXT, client_star TEXT,
                  payload TEXT, state TEXT, result TEXT, code TEXT, updated INTEGER);
                CREATE UNIQUE INDEX IF NOT EXISTS claimed ON operations(scope,op_key)
                  WHERE state IN ('pending','unknown','succeeded');
                CREATE INDEX IF NOT EXISTS codes ON operations(scope,code);
                CREATE TABLE IF NOT EXISTS decisions(
                  reqid TEXT, operator TEXT, evidence TEXT, decision TEXT, created INTEGER);
            """)
        # Only one process owns the ledger. A response durably written before a crash can be recovered.
        with self.db(write=True) as c:
            for row in c.execute("SELECT * FROM operations WHERE scope=? AND state='pending'", (self.scope,)).fetchall():
                try:
                    receipt = json.loads(self.receipt(row['reqid']).read_text(encoding='utf8'))
                except (OSError, ValueError):
                    receipt = {}
                self.finish(c, row, receipt)

    @contextmanager
    def db(self, write=False):
        c = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        c.row_factory = sqlite3.Row
        try:
            c.execute('PRAGMA synchronous=FULL')
            if write:
                c.execute('BEGIN IMMEDIATE')
            yield c
            if write:
                c.commit()
        finally:
            c.close()

    def receipt(self, reqid):
        return self.directory / (reqid + '.json')

    def persist(self, reqid, reply):
        path = self.receipt(reqid)
        with path.with_suffix('.tmp').open('x', encoding='utf8') as f:
            json.dump(reply, f, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(path.with_suffix('.tmp'), path)
        if os.name != 'nt':
            fd = os.open(str(path.parent), os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)

    def finish(self, c, row, receipt, manual=False):
        data, state = None, 'unknown'
        reply = receipt.get('body')
        if receipt.get('http') == 200 and isinstance(reply, dict):
            try:
                data = verified_data(row['kind'], json.loads(row['payload']), reply)
                state = 'succeeded'
            except (ValueError, KeyError, TypeError, AttributeError, OverflowError):
                # The registration contract distinguishes a provider business refusal from a lost receipt.
                if (row['kind'] == 'addplatformaccount' and type(reply.get('code')) is int
                        and reply['code'] != 200 and not reply.get('data')):
                    state = 'rejected'
        if manual and state != 'succeeded':
            raise ValueError('The supplied receipt did not match the original request')
        c.execute('UPDATE operations SET state=?,result=?,code=?,updated=? WHERE reqid=?',
                  (state, json.dumps(data), (data or {}).get('koc_code'), int(time.time()), row['reqid']))

    @staticmethod
    def response(row, reused):
        state = row['state']
        status, message = {'pending': (202, '处理中，请用相同参数复查'),
                           'unknown': (409, '结果待核对，请提供 reqid，勿换 ID 重提'),
                           'succeeded': (200, 'Success'),
                           'rejected': (422, '上游拒绝报备，请核对账号信息和 reqid')}[state]
        return status, dict(code=status, message=message, data=json.loads(row['result'] or 'null'),
                            reqid=row['reqid'], state=state, reused=reused)

    def create(self, kind, body, post):
        star = body['star_user_id']
        external = digest(self.scope, star)[:32]
        payload = dict(body, star_user_id=external)
        key = (digest(kind, star, body['story_id']) if kind == 'getcodeinfo'
               else account_key(body['platform_type'], body['platform_link']))
        with self.db(write=True) as c:
            row = c.execute("""SELECT * FROM operations WHERE scope=? AND op_key=?
                               AND state IN ('pending','unknown','succeeded')""", (self.scope, key)).fetchone()
            if row:
                if row['client_star'] != star:
                    return 409, dict(code=409, message='同一主页已绑定其他达人', data=None)
                return self.response(row, True)
            if key in self.existing:
                return 409, dict(code=409, message='该主页已有机构报备记录，请先核对', data=None)
            rid = uuid.uuid4().hex
            c.execute('INSERT INTO operations VALUES(?,?,?,?,?,?,?,?,?,?)',
                      (rid, self.scope, key, kind, star, json.dumps(payload), 'pending', None, None, int(time.time())))
        receipt = {}
        try:
            http, reply = post(kind, payload, rid)
            receipt = {'http': http, 'body': reply}
        except Exception as exc:
            receipt = {'transport': type(exc).__name__}
        try:
            self.persist(rid, receipt)
        except OSError:
            # SQLite can still commit the provider result if the separate receipt file failed.
            print('receipt_file_error reqid='+rid, flush=True)
        with self.db(write=True) as c:
            row = c.execute('SELECT * FROM operations WHERE reqid=?', (rid,)).fetchone()
            self.finish(c, row, receipt)
            return self.response(c.execute('SELECT * FROM operations WHERE reqid=?', (rid,)).fetchone(), False)

    def ownership(self):
        with self.db() as c:
            rows = c.execute("""SELECT code,client_star,payload FROM operations WHERE scope=? AND kind='getcodeinfo'
                                AND state='succeeded' ORDER BY rowid""", (self.scope,)).fetchall()
        owned, contested = {}, set()
        for code, star, payload in rows:
            if code in owned or digest('code', code) in self.existing:
                contested.add(code)
            owned[code] = (json.loads(payload)['star_user_id'], star)
        for code in contested:
            del owned[code]
        return owned

    def reconcile(self, reqid, operator, evidence, response=None):
        """Operator-only. A negative decision must follow an explicit upstream not-created confirmation."""
        if not operator.strip() or not evidence.strip():
            raise ValueError('operator and evidence required')
        with self.db(write=True) as c:
            row = c.execute("SELECT * FROM operations WHERE scope=? AND reqid=? AND state='unknown'",
                            (self.scope, reqid)).fetchone()
            if not row:
                raise ValueError('Not an unresolved request')
            if response is None:
                c.execute("UPDATE operations SET state='not_created',updated=? WHERE reqid=?", (int(time.time()), reqid))
            else:
                self.finish(c, row, {'http': 200, 'body': response}, manual=True)
            c.execute("INSERT INTO decisions VALUES (?,?,?,?,?)",
                      (reqid, operator, evidence, 'not_created' if response is None else 'created', int(time.time())))
