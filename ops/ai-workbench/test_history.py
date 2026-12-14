"""Run from repository root with python -m unittest discover -s ops/ai-workbench."""
from datetime import datetime, timezone
import json
import sqlite3
import unittest

from features.fb_auto_posts.history import history_page
from features.fb_auto_posts.client import parse_admin_query, FBAutoPostAdminClientError, FB_AUTO_ADMIN_PREFIX


class HistoryTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:', isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.addCleanup(self.db.close)
        self.db.executescript("""
          CREATE TABLE fb_auto_template(id INTEGER,name,status,owner_user_id);
          INSERT INTO fb_auto_template VALUES(1,'visible','enabled','A'),(2,'hidden','enabled','B');
          CREATE TABLE fb_auto_run(id INTEGER,template_id,template_version,status,trigger_type,created_at_utc,
            completed_at_utc,planned_publish_at_utc,total_pages,publishable_pages,missing_token_pages,
            schedule_policy,slot_key,config_json);
          INSERT INTO fb_auto_run VALUES(10,1,1,'completed','manual','2026-12-06T10:00:00Z','','',1,1,0,'','s','{"example":1}'),
            (20,2,1,'completed','auto','2026-12-07T16:00:00Z','','',1,1,0,'','','{}');
          CREATE TABLE fb_auto_due_slot(id,run_id,slot_key,template_id,trigger_type,template_version,
            status,error_code,created_at_utc,updated_at_utc,available_at_utc);
          INSERT INTO fb_auto_due_slot VALUES(1,NULL,'s',1,'manual',1,'preparing','','2026-12-06T09:00:00Z','',''),
              (2,NULL,'s2',1,'manual',1,'pending','','2026-12-06T16:01:00Z','','');
          CREATE TABLE fb_auto_task(id INTEGER,template_id,run_id,page_id TEXT,status,unknown_outcome,
            planned_publish_at_utc,created_at_utc,lease_owner,lease_expires_at_utc,completed_at_utc,material_id,
            content_id,graph_post_id,error_code,skip_reason,prepared_at_utc,prepared_profile,schedule_policy,
            selection_json,error_message);
          CREATE TABLE fb_auto_publish_attempt(task_id,sequence,result_kind,error_code,created_at_utc);
          INSERT INTO fb_auto_publish_attempt VALUES(1,1,'accepted','','');
          CREATE TABLE fb_auto_mobo_wait(run_id,page_id,next_check);
          CREATE TABLE fb_auto_run_page(run_id,page_id,skip_reason,snapshot_status);
          INSERT INTO fb_auto_run_page VALUES(10,'333','hold','skipped');
        """)
        self.db.executemany("""INSERT INTO fb_auto_task
              (id,template_id,run_id,page_id,status,unknown_outcome,planned_publish_at_utc,created_at_utc,selection_json)
              VALUES(?,?,?,?,?,?,?,'2026-12-06T16:00:00Z','{"reason":"ok","private":"private"}')""",
              [(1,1,10,"101","unknown",1,""), (2,1,10,"102","submitted",1,"2026-12-07T15:59:59Z"),
               (3,1,10,"103","submitted",0,""), (4,2,20,"90","unknown",1,""),
               (5,1,10,"55","unknown",1,"2026-12-07T16:00:00Z")] +
              [(n,1,10,str(n),"published",0,"") for n in range(6,60)])

    def connect(self):
        return self.db

    def now_fn(self):
        return datetime(2026,12,14,tzinfo=timezone.utc)

    def _scope_clause(self, actor, alias):
        return ("",()) if actor == '*' else (f" AND {alias}.owner_user_id=?", (actor,))

    def read(self, view, actor='A', **keys):
        return history_page(self, actor, {k:[str(v)] for k,v in dict(keys,view=view).items()}, ValueError)

    def test_task_day_and_flags(self):
        params = {'from':'2026-12-07','to':'2026-12-07','result':'review'}
        self.assertEqual(self.read("tasks",actor='*',**params)['total'], 3)
        rows = self.read('tasks',**params)
        self.assertEqual([r['id'] for r in rows['items']], [2,1])
        self.assertEqual(rows['stats']['attention'],2)
        self.assertEqual(self.read('tasks',page_id=102,**params)['total'],1)
        self.assertNotIn("hidden",json.dumps(rows))
        self.assertNotIn("private",json.dumps(rows))

    def test_manual_plan_dedup_and_detail(self):
        batch = self.read('batches')
        self.assertEqual(batch['total'],2)
        self.assertTrue(batch['polling'])
        self.assertEqual(self.read('batches',plan_id=1)['items'][0]['id'],10)
        self.assertEqual(self.read('batches',status='awaiting_selection')['total'],1)
        self.assertEqual(self.read('config',run_id=10)['config']['example'],1)
        self.assertEqual(self.read('extras',run_id=10)['total'],1)
        self.assertEqual(self.read('info',task_id=1)['items'][0]['result_kind'],'accepted')

    def test_pagination(self):
        first = self.read('detail',run_id=10)
        second = self.read('detail',run_id=10,page=2)
        self.assertEqual(len(first['items']),50)
        self.assertEqual(len(set(t['id'] for t in first['items']+second['items'])),58)
        self.assertEqual(self.read('detail',run_id=10,result='review')['total'],3)

    def test_scoped(self):
        for view in ('config','detail','extras'):
            with self.assertRaises(ValueError):
                self.read(view,run_id=20)
        with self.assertRaises(ValueError):
            self.read('info',task_id=4)
        self.assertEqual(self.read('tasks',task_id=4)['total'],0)

    def test_parameters_and_legacy(self):
        path = FB_AUTO_ADMIN_PREFIX+'/runs'
        self.assertEqual(parse_admin_query(path,'limit=10&offset=0')['limit'],'10')
        self.assertEqual(parse_admin_query(path,'view=tasks&result=review')['result'],'review')
        for query in ('result=review','view=tasks&limit=100','view=tasks&view=detail','view=tasks&owner=A'):
            with self.assertRaises(FBAutoPostAdminClientError):
                parse_admin_query(path,query)
        for params in ({'page':0},{'task_id':'X'},{'result':'oops'},{'from':'2026-06-11','to':'2026-06-10'}):
            with self.assertRaises(ValueError):
                self.read('tasks',**params)
