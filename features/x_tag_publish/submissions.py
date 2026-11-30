"""Durable browser submissions for the X Tag template owner."""
from contextlib import closing
import json
import logging
import os
from pathlib import Path
import re
import sqlite3
import threading
import time

from features.publish_candidate_pool import normalize
from .transport import Error, rpc


def execute(template_id, payload):
    return rpc('http://127.0.0.1:18843', '/api/admin/x-auto-publish/templates/%d/run-now' % template_id,
               os.environ['X_AUTO_POST_INTERNAL_TOKEN'], payload=payload, timeout=600)


class Submissions:
    def __init__(self, path, submit=execute):
        self.path = Path(path)
        self.submit = submit
        self.wake = threading.Event()

    def connect(self):
        db = sqlite3.connect(str(self.path), timeout=5)
        db.row_factory = sqlite3.Row
        return db

    def initialize(self):
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with closing(self.connect()) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS submission(
                id INTEGER PRIMARY KEY, operation TEXT UNIQUE NOT NULL, tenant TEXT NOT NULL,
                owner TEXT NOT NULL, template_id INTEGER NOT NULL, request TEXT NOT NULL,
                actor TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'queued', run_id INTEGER,
                message TEXT NOT NULL DEFAULT '', attempts INTEGER NOT NULL DEFAULT 0,
                due INTEGER NOT NULL DEFAULT 0, created INTEGER NOT NULL)""")
            db.execute("CREATE INDEX IF NOT EXISTS submission_owner ON submission(tenant,owner,id)")
            # Only the gateway owning the bound listening socket starts a worker.
            db.execute("UPDATE submission SET state='queued' WHERE state='processing'")

    @staticmethod
    def item(row):
        return dict(submission_id=row['id'], template_id=row['template_id'], state=row['state'],
                    run_id=row['run_id'], message=row['message'], created=row['created'])

    def accept(self, template_id, body, actor):
        if (set(body) != {'expected_version','candidate_pool','idempotency_key','confirmed'}
                or body['confirmed'] is not True
                or not re.fullmatch(r'[1-9][0-9]{0,8}', str(body['expected_version']))
                or not isinstance(body['idempotency_key'], str)
                or not re.fullmatch(r'[A-Za-z0-9_-]{8,70}', body['idempotency_key'])):
            raise Error('invalid_request', '候选池发布请求无效', 400)
        try:
            body = dict(body, expected_version=int(body['expected_version']), candidate_pool=normalize(body['candidate_pool']))
        except ValueError as exc:
            raise Error('invalid_request', str(exc), 400) from None
        encoded = json.dumps(body, sort_keys=True, separators=(',', ':'))
        identity = {key: actor[key] for key in ('tenant_key', 'user_id', 'name')}
        with closing(self.connect()) as db, db:
            db.execute("""INSERT INTO submission(operation,tenant,owner,template_id,request,actor,created)
                          VALUES(?,?,?,?,?,?,?) ON CONFLICT(operation) DO NOTHING""",
                       (body['idempotency_key'], identity['tenant_key'], identity['user_id'], template_id,
                        encoded, json.dumps(identity), int(time.time())))
            row = db.execute("SELECT * FROM submission WHERE operation=?", (body['idempotency_key'],)).fetchone()
            if (row['tenant'], row['owner'], row['template_id'], row['request']) != (
                    identity['tenant_key'], identity['user_id'], template_id, encoded):
                raise Error('candidate_pool_operation_conflict', '操作标识已用于其他提交', 409)
        self.wake.set()
        return dict(ok=True, **self.item(row))

    def recent(self, actor, submission_id=None):
        args = (actor['tenant_key'], actor['user_id'])
        with closing(self.connect()) as db:
            sql = 'SELECT * FROM submission WHERE tenant=? AND owner=?'
            if submission_id is not None:
                row = db.execute(sql+' AND id=?', (*args, submission_id)).fetchone()
                if not row:
                    raise Error('not_found', '找不到该提交记录', 404)
                return dict(ok=True, items=[self.item(row)])
            rows = db.execute(sql+" ORDER BY (state IN ('queued','processing','retry')) DESC,id DESC LIMIT 20", args)
            return dict(ok=True, items=[self.item(row) for row in rows])

    def process_one(self):
        with closing(self.connect()) as db, db:
            row = db.execute("""SELECT * FROM submission WHERE state IN ('queued','retry') AND due<=?
                                ORDER BY due,id LIMIT 1""", (int(time.time()),)).fetchone()
            if row is None:
                return False
            db.execute("UPDATE submission SET state='processing',attempts=attempts+1 WHERE id=?", (row['id'],))
        run_id, message, due = None, '', 0
        try:
            # Keep the exact owner idempotency key across a lost reply or gateway restart.
            result = self.submit(row['template_id'], dict(json.loads(row['request']), _actor=json.loads(row['actor'])))
            run_id = result.get('run_id')
            if result.get('ok') is not True or type(run_id) is not int or run_id <= 0:
                raise Error('invalid_receipt', '运行回执暂未取得', 502)
            state = 'created'
        except Error as exc:
            run_id, message = None, str(exc)
            if exc.status >= 500 or exc.status in (408, 429):
                state = 'retry'
                due = int(time.time()) + min(300, 5 * 2 ** min(row['attempts'], 6))
            else:
                state = 'rejected'
        with closing(self.connect()) as db, db:
            db.execute("UPDATE submission SET state=?,run_id=?,message=?,due=? WHERE id=?",
                       (state, run_id, message, due, row['id']))
        return True

    def work(self):
        while True:
            self.wake.clear()
            try:
                if self.process_one():
                    continue
            except Exception:
                logging.exception('X Tag submission worker interrupted')
                # This process has exactly one consumer. Resume its original operation.
                try:
                    self.initialize()
                except (OSError, sqlite3.Error):
                    logging.exception('X Tag submission storage unavailable')
            self.wake.wait(5)

    def start(self):
        try:
            self.initialize()
        except (OSError, sqlite3.Error):
            logging.exception('X Tag submission storage unavailable on startup')
        threading.Thread(target=self.work, name='x-tag-submissions', daemon=True).start()
