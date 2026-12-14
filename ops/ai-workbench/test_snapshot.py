from datetime import datetime
import sqlite3
import tempfile
from pathlib import Path
from unittest.mock import patch
import unittest

import snapshot


class SnapshotTests(unittest.TestCase):
    now = datetime(2026,12,14,11,25,tzinfo=snapshot.BJ)

    def test_only_unattempted_owner_holds_can_be_separated(self):
        c = sqlite3.connect(':memory:')
        self.addCleanup(c.close)
        c.execute('CREATE TABLE cover_sync(state,attempts,error,source,updated_at,key)')
        c.executemany('INSERT INTO cover_sync(state,attempts,error,source) VALUES (?,?,?,\'{"task_id":"123","owner_email":"private"}\')', [
            ('custom_pending',0,'person_mapping_not_unique'),
            ('custom_pending',1,'person_mapping_not_unique'),
            ('custom_pending',0,'custom_receipt_ledger_missing'),
            ('confirmed',1,''),('pending',0,'')])
        result = snapshot.cover_totals(c)
        self.assertEqual([r['owner'] for r in result.pop('holds')], [False,False,True])
        self.assertNotIn('private', str(snapshot.cover_totals(c)))
        result.pop('stalled', None)
        self.assertEqual(result, dict(ownerHeld=1,custom_pending=3,confirmed=1,pending=1))

    def test_publication_time_is_not_report_date(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(snapshot, 'DATA', Path(tmp)):
            p = Path(tmp)/'ai-image-daily-v3'/'status.json'
            p.parent.mkdir()
            p.write_text('{"state":"published","report_date":"2026-12-13","published_at":"2026-12-14T03:15:20Z"}')
            self.assertEqual(snapshot.daily(self.now)['publishedBj'], '12-14 11:15')
            self.assertEqual(snapshot.daily(self.now)['lag'], 0)
            p.write_text('{"state":"published","report_date":"2026-12-12"}')
            self.assertNotIn('publishedBj',snapshot.daily(self.now))
            self.assertEqual(snapshot.daily(self.now)['lag'], 1)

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
            CREATE TABLE fb_auto_task(page_id,template_id,status,skip_reason,planned_publish_at_utc,created_at_utc,run_id,graph_post_id,material_id,unknown_outcome);
        """)
        a,b,_ = snapshot.windows(self.now)
        c.execute("INSERT INTO fb_auto_run VALUES(3,14,2,?,1,'{}','completed',?,4)",(a,b))
        c.executemany("INSERT INTO fb_auto_task VALUES(?,14,?,?,?, ?,3,?,?,0)", [
            ('1','skipped',snapshot.MISSING,a,a,'',''), ('1','skipped',snapshot.MISSING,'',a,'',''),
            ('2','skipped',snapshot.MISSING,a,a,'',''), ('2','published','',a,a,'id','asset')])
        c.executemany("INSERT INTO fb_auto_task VALUES('3',3,?,'',? ,?,4,'','',?)", [
            ('unknown',a,a,1), ('submitted','',a,1), ('submitted',a,a,0), ('submitted',b,a,1)])
        result,pages = snapshot.fb(c,snapshot.windows(self.now))
        self.assertEqual(result['week']['reviewByTemplate'], {'3':2})
        self.assertEqual([result['week'][k] for k in ('review','unknown','checking')], [2,1,1])
        self.assertEqual(result['today']['review'], 1)
        self.assertEqual(pages,[['1',2]])
        self.assertEqual(result['week']['pages'],2)
        self.assertEqual(result['samples']['14.2'][0]['materials'],1)
        self.assertEqual(result['samples']['14.2'][0]['confirmed'],1)
