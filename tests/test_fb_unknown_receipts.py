import copy
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ops.fb_unknown_reconcile import worker as w


CHECKED = datetime(2026, 12, 2, 3, tzinfo=timezone.utc)
LINK = 'https://gy.g2flow.com/s2l/fb/42.html'


def task():
    return dict(id=42, run_id=7, template_id=11, page_id='123456789', material_id='55',
                status='unknown', unknown_outcome=1, short_url=LINK,
                message_text='Watch here\n' + LINK, graph_post_id='',
                started_at_utc='2026-12-01T01:00:00+00:00',
                completed_at_utc='2026-12-01T01:02:00+00:00', lease_owner='',
                lease_expires_at_utc='', attempt_count=1, error_code='fb_graph_response_outcome_unknown',
                error_message='发布结果待人工确认', next_reconcile_at_utc='',
                _attempts=[dict(id=1, sequence=1, result_kind='unknown',
                                error_code='fb_graph_response_outcome_unknown',
                                credential_id='9', created_at_utc='2026-12-01T01:02:00+00:00')], _check_count=0)


def post():
    return dict(id='123456789_777', message='Watch here\n' + LINK,
                created_time='2026-12-01T01:01:00+0000',
                **{'from': {'id': '123456789'}},
                attachments={'data': [{'target': {'id': '888'}, 'media_type': 'video'}]})


def video():
    return dict(id='888', description='Watch here\n' + LINK,
                created_time='2026-12-01T01:00:00+0000', **{'from': {'id': '123456789'}},
                status={'video_status': 'ready', 'publishing_phase': {
                    'status': 'complete', 'publish_status': 'published',
                    'publish_time': '2026-12-01T01:01:00+0000'}})


class Reader(w.GraphReader):
    def __init__(self, responses):
        self.responses = iter(responses)
        self.calls = []

    def get(self, path, token, params):
        self.calls.append((path, dict(params)))
        return next(self.responses)


class EvidenceTests(unittest.TestCase):
    def test_exact_unique_post_and_published_video(self):
        reader = Reader([{'data': [post()]}, video()])
        result = reader.inspect(task(), 'secret')
        self.assertEqual(result['outcome'], 'published')
        self.assertEqual(result['video_id'], '888')
        self.assertNotIn('secret', json.dumps(result))

    def test_no_match_is_unknown_not_failure(self):
        self.assertEqual(Reader([{'data': []}]).inspect(task(), 'secret')['outcome'], 'not_found')

    def test_duplicate_exact_posts_are_not_guessed(self):
        second = post(); second['id'] = '123456789_778'
        self.assertEqual(Reader([{'data': [post(), second]}]).inspect(task(), '')['outcome'], 'ambiguous')

    def test_cross_page_false_match_is_rejected(self):
        row = post(); row['from']['id'] = '999999999'
        self.assertEqual(Reader([{'data': [row]}]).inspect(task(), '')['outcome'], 'evidence_mismatch')

    def test_wrong_video_owner_or_link_cannot_confirm(self):
        for key, value in [('from', {'id': '999999999'}), ('description', LINK.replace('42.html', '421.html'))]:
            row = video(); row[key] = value
            self.assertEqual(Reader([{'data': [post()]}, row]).inspect(task(), '')['outcome'], 'evidence_mismatch')

    def test_ready_alone_is_not_a_publication_receipt(self):
        row = video(); row['status']['publishing_phase'] = {'status': 'in_progress'}
        self.assertEqual(Reader([{'data': [post()]}, row]).inspect(task(), '')['outcome'], 'processing')

    def test_pagination_uses_cursor_on_fixed_page(self):
        reader = Reader([{'data': [], 'paging': {'next': 'https://evil.invalid/?access_token=secret',
                                               'cursors': {'after': 'cursor'}}},
                         {'data': [post()]}, video()])
        self.assertEqual(reader.inspect(task(), 'secret')['outcome'], 'published')
        self.assertEqual(reader.calls[1][0], '123456789/published_posts')
        self.assertEqual(reader.calls[1][1]['after'], 'cursor')

    def test_incomplete_scan_never_confirms_unique_match(self):
        reader = Reader([{'data': [post()], 'paging': {'next': 'opaque'}}])
        self.assertEqual(reader.inspect(task(), '')['outcome'], 'scan_incomplete')

    def test_link_is_not_a_substring_match(self):
        for value in [LINK + '1', 'https://evil.test/?redirect=' + LINK, LINK + '/extra']:
            self.assertFalse(w.GraphReader.exact_link(value, LINK))
        self.assertTrue(w.GraphReader.exact_link('Watch: ' + LINK + '\n', LINK))

    def test_known_id_uses_direct_readback(self):
        row = task(); row['graph_post_id'] = '888'
        reader = Reader([video()])
        self.assertEqual(reader.inspect(row, '')['outcome'], 'published')
        self.assertEqual(len(reader.calls), 1)


class StateTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / 'state.sqlite3'
        t = task()
        self.conn = sqlite3.connect(self.path)
        fields = [key for key in t if not key.startswith('_')]
        self.conn.execute('CREATE TABLE fb_auto_task(' + ','.join(
            key + (' INTEGER' if isinstance(t[key], int) else ' TEXT') for key in fields) + ')')
        self.conn.execute('INSERT INTO fb_auto_task VALUES(' + ','.join('?' for _ in fields) + ')', [t[key] for key in fields])
        self.conn.executescript('''
            CREATE TABLE fb_auto_run(id INTEGER PRIMARY KEY,status TEXT,completed_at_utc TEXT);
            INSERT INTO fb_auto_run VALUES(7,'attention_required','');
            CREATE TABLE fb_auto_mobo_wait(run_id INTEGER);
            CREATE TABLE fb_auto_publish_attempt(id INTEGER,task_id INTEGER,sequence INTEGER,
                result_kind TEXT,error_code TEXT,credential_id TEXT,created_at_utc TEXT);
            CREATE TABLE fb_auto_publish_ledger(task_id INTEGER PRIMARY KEY,page_id TEXT,material_id TEXT,
                status TEXT,graph_post_id TEXT,definite_attempts INTEGER,unknown_outcome INTEGER,
                error_code TEXT,created_at_utc TEXT,updated_at_utc TEXT);
            INSERT INTO fb_auto_publish_ledger VALUES(42,'123456789','55','unknown','',1,1,'original','old','old');
        ''')
        a = t['_attempts'][0]
        self.conn.execute('INSERT INTO fb_auto_publish_attempt VALUES(?,?,?,?,?,?,?)',
                          (a['id'], 42, a['sequence'], a['result_kind'], a['error_code'], a['credential_id'], a['created_at_utc']))
        self.conn.executescript(w.SCHEMA)
        self.conn.commit()
        self.frozen = w.candidates(self.path, [7], 20, CHECKED)[0]

    def tearDown(self):
        self.conn.close(); self.temp.cleanup()

    def proof(self):
        return Reader([{'data': [post()]}, video()]).inspect(self.frozen, '')


    def mobo(self):
        link = 'https://ai.yingliangads.com/m/a_b-c-0123456789'
        target = 'https://eng.moboreels.com/detail/abc123'
        snapshot = dict(message_template='{{m_url}}', material=dict(material_id='55', content_id='88',
                        moboreels_story_id='88'), link=dict(short_url=link, target_url=target, story_id='88',
                        status='succeeded', short_link_id='a'*64, promotion_key='b'*64, promotion_request_id='r'))
        self.conn.executescript("""
            ALTER TABLE fb_auto_task ADD COLUMN moboreels_json TEXT;
            ALTER TABLE fb_auto_task ADD COLUMN long_url TEXT;
            ALTER TABLE fb_auto_task ADD COLUMN content_id TEXT;
            ALTER TABLE fb_auto_run ADD COLUMN config_json TEXT;
        """)
        self.conn.execute("UPDATE fb_auto_task SET moboreels_json=?,short_url=?,long_url=?,content_id='88',message_text=?",
                          (json.dumps(snapshot), link, target, link+'\nWatch'))
        self.conn.execute("UPDATE fb_auto_run SET config_json=?", (json.dumps(dict(material_products=['社媒moboreel'])),))
        self.conn.commit()
        return link, w.candidates(self.path,[7],10,CHECKED)[0]

    def test_frozen_mobo_requires_both_page_post_and_video(self):
        link, t = self.mobo()
        p, v = post(), video()
        p['message'] = v['description'] = t['message_text']
        result = Reader([{'data':[p]},v]).inspect(t,'')
        self.assertEqual(result['outcome'],'published')
        self.assertEqual(Reader([{'data':[p]},video()]).inspect(t,'')['outcome'],'evidence_mismatch')
        second = dict(p, id='123456789_999')
        self.assertEqual(Reader([{'data':[p,second]}]).inspect(t,'')['outcome'],'ambiguous')
        self.assertEqual(w.record(self.path,t,result,CHECKED),'published')

    def test_mobo_reject_wrong_binding_or_product(self):
        link, t = self.mobo()
        for sql in ("UPDATE fb_auto_task SET material_id='42'", "UPDATE fb_auto_task SET content_id='87'",
                    "UPDATE fb_auto_task SET long_url='https://example.com'",
                    "UPDATE fb_auto_task SET moboreels_json='{}'", "UPDATE fb_auto_task SET moboreels_json='xx'",
                    "UPDATE fb_auto_run SET config_json='{}'"):
            with self.subTest(sql=sql):
                self.conn.execute(sql)
                self.conn.row_factory=sqlite3.Row
                obj=w.snapshot(self.conn, self.conn.execute("select * from fb_auto_task").fetchone())
                self.assertEqual(Reader([]).inspect(obj,'')['outcome'],'identity_missing')
                self.conn.rollback()
        self.assertEqual(Reader([]).inspect(dict(t,message_text=link+'other'),'')['outcome'],'identity_missing')

    def test_mobo_link_collision_during_readback(self):
        link,t=self.mobo()
        self.conn.execute("CREATE TABLE fb_video_task(page_id TEXT, short_url TEXT)")
        self.conn.execute("INSERT INTO fb_video_task VALUES(?,?)",(t['page_id'],link))
        self.conn.commit()
        self.assertEqual(w.record(self.path,t,self.proof(),CHECKED),'state_changed')
        self.assertEqual(Reader([]).inspect(w.candidates(self.path,[7],10,CHECKED)[0],'')['outcome'],'identity_missing')

    def test_duplicate_mobo_auto_link(self):
        link,t=self.mobo()
        values = list(self.conn.execute("SELECT * FROM fb_auto_task").fetchone())
        values[0] = 43
        self.conn.execute('INSERT INTO fb_auto_task VALUES(' + ','.join('?' for _ in values) + ')',values)
        self.conn.commit()
        for row in w.candidates(self.path,[7],10,CHECKED):
            self.assertEqual(Reader([]).inspect(row,'')['outcome'],'identity_missing')

    def test_positive_receipt_atomically_updates_task_ledger_and_run(self):
        before = self.conn.execute('SELECT * FROM fb_auto_publish_attempt').fetchall()
        self.assertEqual(w.record(self.path, self.frozen, self.proof(), CHECKED), 'published')
        self.assertEqual(self.conn.execute('SELECT status,graph_post_id,unknown_outcome FROM fb_auto_task').fetchone(), ('published', '888', 0))
        self.assertEqual(self.conn.execute('SELECT status,graph_post_id FROM fb_auto_publish_ledger').fetchone(), ('published', '888'))
        self.assertEqual(self.conn.execute('SELECT status FROM fb_auto_run').fetchone()[0], 'completed')
        self.assertEqual(self.conn.execute('SELECT * FROM fb_auto_publish_attempt').fetchall(), before)
        self.assertEqual(w.record(self.path, self.frozen, self.proof(), CHECKED), 'state_changed')

    def test_no_result_preserves_unknown_ledger_and_records_next_check(self):
        ledger = self.conn.execute('SELECT * FROM fb_auto_publish_ledger').fetchone()
        self.assertEqual(w.record(self.path, self.frozen, {'outcome': 'not_found'}, CHECKED), 'not_found')
        self.assertEqual(self.conn.execute('SELECT * FROM fb_auto_publish_ledger').fetchone(), ledger)
        state = self.conn.execute('SELECT status,unknown_outcome,error_message,next_reconcile_at_utc FROM fb_auto_task').fetchone()
        self.assertEqual(state[:2], ('unknown', 1)); self.assertIn('未查到', state[2])
        self.assertTrue(state[3]); self.assertFalse(w.candidates(self.path, [7], 20, CHECKED))
        self.assertEqual(len(w.candidates(self.path, [7], 20, CHECKED + timedelta(minutes=6))), 1)

    def test_late_receipt_or_active_lease_prevents_overwrite(self):
        for sql in ["UPDATE fb_auto_task SET graph_post_id='999'", "UPDATE fb_auto_task SET lease_expires_at_utc='2027-01-01T00:00:00+00:00'"]:
            self.conn.execute(sql); self.conn.commit()
            self.assertEqual(w.record(self.path, self.frozen, self.proof(), CHECKED), 'state_changed')
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM fb_auto_receipt_lookup_audit').fetchone()[0], 0)

    def test_new_attempt_during_lookup_prevents_overwrite(self):
        self.conn.execute("INSERT INTO fb_auto_publish_attempt VALUES(2,42,2,'unknown','','9','2026-12-01T01:03:00+00:00')")
        self.conn.commit()
        self.assertEqual(w.record(self.path, self.frozen, self.proof(), CHECKED), 'state_changed')

    def test_video_already_bound_elsewhere_does_not_get_reassigned(self):
        self.conn.execute("CREATE TABLE fb_video_task(graph_post_id TEXT)")
        self.conn.execute("INSERT INTO fb_video_task VALUES('888')"); self.conn.commit()
        self.assertEqual(w.record(self.path, self.frozen, self.proof(), CHECKED), 'receipt_conflict')
        self.assertEqual(self.conn.execute('SELECT status FROM fb_auto_task').fetchone()[0], 'unknown')

    def test_per_task_source_error_is_local(self):
        class Pages:
            def eligible_credentials(self, _):
                raise RuntimeError('contains secret')
        result = w.lookup(self.frozen, Pages(), None)
        self.assertEqual(result, {'outcome': 'source_unavailable'})

    def test_malformed_task_is_delayed_so_other_tasks_are_not_starved(self):
        args = SimpleNamespace(apply=True, db=self.path, run_id=[7], max_tasks=20)
        with patch.object(w, 'lookup', side_effect=ValueError('secret details')):
            results = w.run(args, None, SimpleNamespace(deadline=float('inf')))
        self.assertEqual(results[0]['outcome'], 'inspection_error')
        message = self.conn.execute('SELECT error_message FROM fb_auto_task').fetchone()[0]
        self.assertIn('核对发生异常', message)
        self.assertNotIn('secret details', message)
        self.assertFalse(w.candidates(self.path, [7], 20, w.now()))

    def test_due_retry_is_not_starved_by_uninspected_history(self):
        w.record(self.path, self.frozen, {'outcome': 'not_found'}, CHECKED - timedelta(minutes=10))
        values = list(self.conn.execute('SELECT * FROM fb_auto_task').fetchone())
        for identity in range(43, 63):
            values[0] = identity
            self.conn.execute('INSERT INTO fb_auto_task VALUES(' + ','.join('?' for _ in values) + ')', values)
        self.conn.commit()
        rows = w.candidates(self.path, [7], 4, CHECKED)
        self.assertEqual(len(rows), 4)
        self.assertEqual(rows[0]['id'], 42)
        self.assertEqual(rows[1]['id'], 62)


if __name__ == '__main__':
    unittest.main()
