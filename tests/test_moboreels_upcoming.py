import re
import sqlite3
import unittest
from unittest.mock import patch

from features import moboreels_upcoming as upcoming
from features import moboreels_launch_time as launch


class UpcomingCatalogTests(unittest.TestCase):
    now = 1_800_000_000

    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.db.row_factory = sqlite3.Row
        self.addCleanup(self.db.close)
        self.db.executescript("""
            ATTACH ':memory:' AS ads_ai;
            CREATE TABLE ads_ai.cdreader_koc_drama(
                institution_user_id TEXT,project_type INTEGER,story_id TEXT,
                is_show INTEGER,lang_id INTEGER,story_name TEXT,source_publish_time TEXT);
            CREATE TABLE ads_custom_source(id INTEGER, data_source_id TEXT, data_source INTEGER,
                product TEXT COLLATE NOCASE, language TEXT, type INTEGER, is_delete INTEGER,
                video_duration INTEGER, url TEXT);
        """)
        active = patch.object(upcoming, 'institution_id', return_value='studio')
        active.start()
        self.addCleanup(active.stop)

    def select(self, sql, params):
        self.assertNotIn('ads_drama_info', sql)
        sql = re.sub(r' FORCE INDEX\(\w+\)', '', sql).replace('%s', '?')
        return [dict(row) for row in self.db.execute(sql, params)]

    def listing(self, cid, after=3600, shown=1, lang_id=3, institution='studio', project=2, raw=None):
        value = launch.text_at(self.now + after) if raw is None else raw
        self.db.execute('INSERT INTO ads_ai.cdreader_koc_drama VALUES(?,?,?,?,?,?,?)',
                        (institution,project,cid,shown,lang_id,'title '+cid,value))

    def discover(self, window='-1~0', **kwargs):
        return upcoming.discover(self.select, 'main', window, self.now, **kwargs)

    def assess(self, plan, when, language='en'):
        return upcoming.assess(self.select, 'main', plan, language, when)

    def test_social_window_is_inclusive_and_institution_scoped_without_product_table(self):
        for cid, after in [('start',0), ('end',86400), ('outside',86401), ('past',-1)]:
            self.listing(cid, after=after)
        self.listing('foreign', institution='other')
        self.listing('book', project=1)
        self.listing('blank', raw='')
        self.listing('invalid', raw=launch.text_at(self.now)[:10] + ' 99:00:00')
        plan = self.discover()
        self.assertEqual(set(plan['stories']), {'start','end'})
        self.assertEqual(plan['time_source'], launch.TIME_SOURCE)
        self.assertIn('past', self.discover('-1~1')['stories'])
        self.assertFalse(any(upcoming.applies(v) for v in (0,7,'0~7',None,'')))
        self.assertTrue(upcoming.applies('【-2～-1】'))

    def test_original_ids_recheck_only_latest_social_time_and_visibility(self):
        self.listing('a', after=1800, shown=0, lang_id=-1)
        plan = self.discover()
        self.listing('b', after=1800)
        self.assertEqual(set(self.assess(plan,self.now).pending), {'a'})
        self.db.execute("UPDATE ads_ai.cdreader_koc_drama SET source_publish_time=?,is_show=1,lang_id=3 WHERE story_id='a'",
                        (launch.text_at(self.now+90000),))
        self.assertFalse(self.assess(plan,self.now+1800).ready)
        self.assertEqual(self.assess(plan,self.now+90000).ready, {'a':{'name':'title a','at':self.now+90000}})
        self.db.execute("UPDATE ads_ai.cdreader_koc_drama SET source_publish_time='' WHERE story_id='a'")
        self.assertIsNone(self.assess(plan,self.now+90001).retry_at)

    def test_provider_visibility_wait_and_legacy_plan_time_is_not_a_fallback(self):
        self.listing('a', after=20, shown=0, lang_id=-1)
        plan = self.discover()
        plan.pop('time_source')
        plan['stories']['a']['at'] = self.now - 500
        self.assertFalse(self.assess(plan,self.now+10).ready)
        self.assertIn('a', self.assess(plan,self.now+70).pending)
        self.db.execute('UPDATE ads_ai.cdreader_koc_drama SET is_show=1,lang_id=3')
        self.assertEqual(self.assess(plan,self.now+80).ready['a']['at'], self.now+20)

    def test_language_and_institution_remain_provider_scoped(self):
        self.listing('x', after=0, lang_id=4, institution='other')
        self.listing('x', after=0, lang_id=3)
        self.listing('p', after=0, lang_id=23)
        plan = self.discover()
        self.assertFalse(self.assess(plan,self.now,'es').ready)
        self.assertEqual(set(self.assess(plan,self.now,'en').ready), {'x'})
        self.assertIn('p',self.assess(plan,self.now,'pl').ready)

    def test_material_hints_do_not_reserve_or_gate_new_arrivals(self):
        self.listing('a', after=0, lang_id=5)
        values = [(i,'a',6,product,lang,2,0,duration,'https://media.test/a') for i,product,lang,duration in
                  [(1,'Moboreels','pt',300),(2,'Dramawave','pt',300),(3,'Moboreels','en',300),
                   (4,'Moboreels','pt',7000)]]
        self.db.executemany('INSERT INTO ads_custom_source VALUES(?,?,?,?,?,?,?,?,?)',values)
        config = {'material_products':['Moboreels'], 'material_rule':{'duration_min_seconds':300,'duration_max_seconds':6000}}
        plan = self.discover(material_config=config)
        self.assertEqual(plan['stories']['a']['source_material_count'],1)
        self.assertEqual(plan['stories']['a']['example_material_id'],'1')
        self.db.execute('DELETE FROM ads_custom_source')
        self.assertIn('a',self.assess(plan,self.now,'pt-br').ready)
        self.db.execute('DROP TABLE ads_custom_source')
        with self.assertLogs(upcoming.__name__, level='WARNING'):
            partial = self.discover(material_config=config)
        self.assertEqual(partial['material_scan'],'unavailable')
        self.assertNotIn('source_material_count',partial['stories']['a'])
        self.assertIn('a',self.assess(partial,self.now,'pt-br').ready)
