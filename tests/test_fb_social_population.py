"""Run the production population SQL through the broker and a real fixture DB."""
from decimal import Decimal
import re
import sqlite3
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from features.fb_auto_posts import social_population as population
from features.fb_auto_posts.metrics import MetricTotals
from features.fb_video_publish.query_broker import validate_query


class PopulationTest(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        self.db.execute("ATTACH DATABASE ':memory:' AS kunlunads_dev")
        self.db.execute("ATTACH DATABASE ':memory:' AS ads_setting")
        self.db.execute('''CREATE TABLE kunlunads_dev.ads_drama_info (
            id INTEGER PRIMARY KEY, app_id TEXT, content_id TEXT COLLATE NOCASE,
            language TEXT, release_status INTEGER, deploy_time INTEGER,
            resource_type_v2 TEXT, series_code TEXT)''')
        self.db.execute('CREATE INDEX kunlunads_dev.ac ON ads_drama_info(app_id,content_id,id)')
        self.db.execute('''CREATE TABLE ads_setting.ads_facebook_post_blacklist (
            content_id TEXT, type INTEGER, is_delete INTEGER)''')
        self.mysql = SimpleNamespace(schema='kunlunads_dev', blacklist_schema='ads_setting', select=self.select)
        self.config = dict(app_id='1479', drama_rule=dict(resource_type_v2=[],
            spend_min=None, spend_max=None, roas_min=None, roas_max=None,
            social_top_percent=dict(metric='likes',percent=10)))
        self.metrics = SimpleNamespace(by_drama={})
        self.known = {}
        self.socials = {lang: SimpleNamespace(matches=lambda level,cid:cid!='social-excluded',
            rules={'drama':(self.known,)}, catalog='dramawave',
            percentile_value=lambda level,cid,metric:self.known.get(('dramawave',cid)))
                        for lang in ('en','ja')}
        self.reads = []

    def select(self, sql, args):
        validate_query(dict(sql=sql, params=list(args), schema=self.mysql.schema,
                            blacklist_schema=self.mysql.blacklist_schema))
        # SQLite has the same tested relational semantics, but no MySQL index hints.
        translated = re.sub(r' FORCE INDEX\(ac\)', '', sql).replace('%s','?')
        rows = [dict(row) for row in self.db.execute(translated, args)]
        self.reads.append(len(rows))
        return rows

    def add(self, identity, cid, lang='en', app='1479', released=1, deployed=50, kind='1', series=''):
        self.db.execute('INSERT INTO kunlunads_dev.ads_drama_info VALUES(?,?,?,?,?,?,?,?)',
                        (identity,app,cid,lang,released,deployed,kind,series))
        self.known['dramawave',cid] = 1

    def test_latest_eligible_row_languages_blacklists_and_pages(self):
        self.add(1,'changed','en'); self.add(2,'changed','japanese')
        self.add(3,'outside-language','en'); self.add(4,'outside-language','fr')
        self.add(5,'unreleased-latest'); self.add(6,'unreleased-latest','ja',released=0)
        self.add(7,'outside-window'); self.add(8,'outside-window','ja',deployed=101)
        self.add(9,'wrong-app',app='other')
        self.add(10,'blocked-drama'); self.add(11,'blocked-series',series='series-1')
        self.add(12,'deleted-blacklist'); self.add(13,'social-excluded')
        self.add(14,'paid-excluded'); self.add(15,'   ')
        self.add(16,'at-lower-bound',deployed=0); self.add(17,'at-upper-bound',deployed=100)
        self.db.executemany('INSERT INTO ads_setting.ads_facebook_post_blacklist VALUES(?,?,?)',
                            [('blocked-drama',1,0),('series-1',0,0),('deleted-blacklist',1,1)])
        self.metrics.by_drama['paid-excluded'] = MetricTotals(Decimal(100))
        self.config['drama_rule']['spend_max'] = '50'
        with patch.object(population,'PAGE_SIZE',2):
            result = population.drama_populations(self.mysql,self.config,self.metrics,self.socials,0,100)
        self.assertEqual(result,dict(en={'unreleased-latest','outside-window','deleted-blacklist','at-upper-bound'},
                                     ja={'changed'}))
        self.assertGreater(len(self.reads),1)
        self.assertLessEqual(max(self.reads),2)

    def test_type_filter_is_applied_before_latest_selection(self):
        self.add(1,'same','en',kind='1'); self.add(2,'same','ja',kind='2')
        self.config['drama_rule']['resource_type_v2'] = ['1']
        self.assertEqual(population.drama_populations(self.mysql,self.config,self.metrics,self.socials,0,100),
                         dict(en={'same'},ja=set()))

    def test_population_is_not_cut_at_broker_row_limit(self):
        self.db.executemany('INSERT INTO kunlunads_dev.ads_drama_info VALUES(?,?,?,?,?,?,?,?)',
            ((i,'1479',str(i),'en',1,50,'1','') for i in range(1,20002)))
        self.known.update({('dramawave',str(i)):1 for i in range(1,20002)})
        # The server's older SQLite fixture has 999 bind slots; production uses MySQL.
        with patch.object(population,'PAGE_SIZE',800):
            result = population.drama_populations(self.mysql,self.config,self.metrics,self.socials,0,100)
        self.assertEqual(len(result['en']),20001)
        self.assertLessEqual(max(self.reads),1000)

    def test_unknown_is_excluded_and_known_zero_stays(self):
        self.add(1,'known-zero'); self.add(2,'unknown'); self.add(3,'no-effect-row')
        self.known['dramawave','known-zero'] = 0
        self.known['dramawave','unknown'] = None
        del self.known['dramawave','no-effect-row']
        self.assertEqual(population.drama_populations(self.mysql,self.config,self.metrics,self.socials,0,100),
                         dict(en={'known-zero'},ja=set()))


if __name__ == '__main__':
    unittest.main()
