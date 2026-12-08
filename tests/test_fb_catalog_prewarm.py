from datetime import datetime, timezone
import sqlite3
import unittest

from features.fb_auto_posts.catalog_freshness import PREWARM_INTERVAL, IDLE_AFTER_BUILD
from scripts.fb_catalog_refresh import refresh_reason


class PrewarmTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.db.executescript("""
            CREATE TABLE fb_auto_template(id,status,current_version);
            CREATE TABLE fb_auto_template_version(template_id,version,config_json);
            CREATE TABLE fb_auto_due_slot(template_id,template_version,status,trigger_type,created_at_utc);
            INSERT INTO fb_auto_template VALUES (11,'enabled',7);
            INSERT INTO fb_auto_template_version VALUES (11,7,
                '{"drama_launch_window_days":0,"app_id":"1479","material_data_source":6}');
        """)
        self.start = 86400

    def reason(self, elapsed, built_in=500, enabled=True):
        return refresh_reason(self.db, self.start, self.start+built_in, self.start+elapsed, enabled)

    def add_due(self, method, submitted):
        when = datetime.fromtimestamp(self.start+submitted, timezone.utc).isoformat()
        self.db.execute("INSERT INTO fb_auto_due_slot VALUES (11,7,'pending',?,?)", (method,when))

    def test_refresh_without_submission_and_rest_after_long_build(self):
        self.assertIsNone(self.reason(PREWARM_INTERVAL-1))
        self.assertEqual(self.reason(PREWARM_INTERVAL), 'background')
        self.assertIsNone(self.reason(3900, built_in=3500))
        self.assertEqual(self.reason(3500+IDLE_AFTER_BUILD, built_in=3500), 'background')
        self.assertIsNone(self.reason(PREWARM_INTERVAL, enabled=False))
        self.db.execute("UPDATE fb_auto_template SET status='disabled'")
        self.assertIsNone(self.reason(PREWARM_INTERVAL))

    def test_manual_reuse_and_automatic_trigger_freshness(self):
        self.add_due('manual', 700)
        self.assertIsNone(self.reason(710))
        self.assertEqual(self.reason(5500), 'due_slot')
        self.add_due('auto', 600)
        self.assertEqual(self.reason(710), 'due_slot')
        self.db.execute("UPDATE fb_auto_due_slot SET status='done' WHERE trigger_type='auto'")
        self.assertIsNone(self.reason(710))
