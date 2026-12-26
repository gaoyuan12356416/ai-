import unittest, json, time
from unittest.mock import patch
from types import SimpleNamespace
from tests import test_story_copy as fixtures
from features.story_copy import alerts, store, sources
from features.pipeline_dispatch.fb_native import FBNativeBridge
class DeadlineTests(unittest.TestCase):
    setUp=fixtures.CaptionTests.setUp
    def prepare(self):
        with store.connection(self.fb) as d:
            d.executescript("""
            ALTER TABLE fb_auto_task ADD COLUMN status TEXT DEFAULT 'ready';
            ALTER TABLE fb_auto_task ADD COLUMN graph_post_id TEXT DEFAULT '';
            ALTER TABLE fb_auto_task ADD COLUMN unknown_outcome INTEGER DEFAULT 0;
            ALTER TABLE fb_auto_task ADD COLUMN planned_publish_at_utc TEXT;
            INSERT INTO fb_auto_task(id) VALUES(1);
            CREATE TABLE fb_auto_publish_attempt(task_id INTEGER);
            """)
            d.executescript(store.RECEIPTS)
        self.bridge=FBNativeBridge(SimpleNamespace(store=SimpleNamespace(connect=lambda:store.connection(self.fb))))
        self.eligible=patch.object(store,'eligible',return_value=True)
        self.mock=self.eligible.start();self.addCleanup(self.eligible.stop)
    def test_defer_bound(self):
        self.prepare()
        for t,expected in [(1000,True),(1030,True),(1060,True),(1090,True),(1120,False),(1200,False)]:
            with patch.object(time,'time',return_value=t):
                self.assertEqual(self.bridge._waiting_for_caption(1),expected)
    def test_exclusions(self):
        self.prepare()
        self.mock.return_value=False
        self.assertFalse(self.bridge._waiting_for_caption(1))
        self.mock.return_value=True
        with store.connection(self.fb) as d:d.execute("INSERT INTO fb_auto_publish_attempt VALUES(1)");d.commit()
        self.assertFalse(self.bridge._waiting_for_caption(1))
    def test_ready_terminal(self):
        self.prepare()
        with store.connection() as d:
            d.execute("INSERT INTO jobs(key,state) VALUES('fb:auto:1','pending')");d.commit()
            for state in ['generating','retry_wait','ready','failed','manual','legacy']:
                d.execute("UPDATE jobs SET state=?",(state,));d.commit()
                self.assertEqual(self.bridge._waiting_for_caption(1),state in ['generating','retry_wait'])
    def test_window(self):
        self.prepare()
        with patch.object(sources,"initial_mark",return_value=0),patch.object(sources,"discover_family") as scan,store.connection() as d:
            sources.discover_new_fb(d);sources.discover_new_fb(d)
            scan.assert_called_once_with(d,"fa",window=(0,1))
    def test_all_receipts(self):
        rows=[dict(endpoint="fb",key=str(i),title="A",language="pl",reason="story_focus_mismatch" if i==9 else "not_ready_at_publish",publication="已确认发布",outcome="legacy") for i in range(10)]
        for i in range(9):rows[i]['generation_at_take']="未开始生成" if i<7 else "已开始但未就绪"
        msg=alerts.message_for([dict(body=json.dumps(rows),created=1)])
        for label in ("已确认发布 10 条","未开始生成 7 条","已开始但未就绪 2 条","其他原因 1 条"):self.assertIn(label,msg)
