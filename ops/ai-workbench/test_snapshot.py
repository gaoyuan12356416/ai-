from datetime import datetime
import sqlite3
import unittest

import snapshot


class SnapshotTests(unittest.TestCase):
    now = datetime(2026,12,14,11,25,tzinfo=snapshot.BJ)

    def test_beijing_periods(self):
        self.assertEqual(snapshot.windows(self.now), ('2026-12-06T16:00:00','2026-12-13T16:00:00','2026-12-14T16:00:00'))

    def test_receipts_and_occurrence_have_different_dates(self):
        c = sqlite3.connect(':memory:')
        self.addCleanup(c.close)
        c.execute('CREATE TABLE tt_auto_task (scheduled_at_utc,status,publish_id,publish_url,published_at_utc)')
        a,b,_ = snapshot.windows(self.now)
        c.executemany('INSERT INTO tt_auto_task VALUES (?,?,?,?,?)', [
            (a,'published','1','',b), (a,'reconciling','2','',a), (b,'no_candidate','','',''),
            (a,'published','1','',b)])
        result = snapshot.tt(c,snapshot.windows(self.now))
        self.assertEqual(result['week'],dict(planned=3,confirmed=1,missingLinks=1,actual=0,review=1,failed=0,noCandidate=0))
        self.assertEqual(result['today']['actual'],1)
        self.assertEqual(result['today']['noCandidate'],1)

    def test_fb_dedup_and_versioned_run(self):
        c = sqlite3.connect(':memory:')
        self.addCleanup(c.close)
        c.executescript("""
            CREATE TABLE fb_auto_run (id,template_id,template_version,planned_publish_at_utc,queued_tasks,config_json,status,completed_at_utc,total_pages);
            CREATE TABLE fb_auto_task(page_id,template_id,status,skip_reason,planned_publish_at_utc,created_at_utc,run_id,graph_post_id,material_id);
        """)
        a,b,_ = snapshot.windows(self.now)
        c.execute("INSERT INTO fb_auto_run VALUES(3,14,2,?,1,'{}','completed',?,4)",(a,b))
        c.executemany("INSERT INTO fb_auto_task VALUES(?,14,?,?,?, ?,3,?,?)", [
            ('1','skipped',snapshot.MISSING,a,a,'',''), ('1','skipped',snapshot.MISSING,'',a,'',''),
            ('2','skipped',snapshot.MISSING,a,a,'',''), ('2','published','',a,a,'id','asset')])
        result,pages = snapshot.fb(c,snapshot.windows(self.now))
        self.assertEqual(pages,[['1',2]])
        self.assertEqual(result['week']['pages'],2)
        self.assertEqual(result['samples']['14.2'][0]['materials'],1)
        self.assertEqual(result['samples']['14.2'][0]['confirmed'],1)
