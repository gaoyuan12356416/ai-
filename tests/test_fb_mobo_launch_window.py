import re
import sqlite3
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from features.fb_auto_posts.repositories import MaterialRepository
from features import moboreels_launch_time as launch


class MoboLaunchWindowTests(unittest.TestCase):
    def setUp(self):
        self.now = 1_800_000_000
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.row_factory = sqlite3.Row
        db.executescript("""
            ATTACH ':memory:' AS ads_ai;
            CREATE TABLE ads_ai.cdreader_koc_drama (
                story_id TEXT, institution_user_id TEXT, project_type INTEGER,
                is_show INTEGER, story_name TEXT, introduce TEXT,source_publish_time TEXT,
                lang_id INTEGER DEFAULT 3, channel_text TEXT DEFAULT '', c_name TEXT DEFAULT '');
            CREATE TABLE ads_drama_info (content_id TEXT, app_id INTEGER, published_at INTEGER);
            CREATE TABLE ads_custom_source (
                id INTEGER PRIMARY KEY, data_source_id TEXT, data_source INTEGER,
                product TEXT, type INTEGER, is_delete INTEGER, url TEXT,
                name TEXT, tag_name TEXT, language TEXT, video_duration INTEGER);
            CREATE TABLE ads_custom_source_insight (
                product TEXT COLLATE NOCASE, platform INTEGER, dt TEXT, data_source INTEGER,
                source_type INTEGER, data_source_id TEXT, resource_id TEXT, spend NUMERIC, af_revenue0 NUMERIC);
        """)
        self.db = db

        class Source:
            schema = 'main'

            def select(self, sql, params):
                sql = re.sub(r' FORCE INDEX\(\w+\)', '', sql).replace('%s', '?')
                return [dict(row) for row in db.execute(sql, params)]

        self.repo = MaterialRepository(Source(), now_fn=lambda: datetime.fromtimestamp(self.now, timezone.utc))
        self.config = dict(message_template='{{m_url}}', material_products=['Moboreels', 'Moboshort'],
                           language='en', material_data_source=6,
                           material_rule=dict(duration_min_seconds=300, duration_max_seconds=6000))

    def story(self, mid, at, *, app=2373, shown=1, raw=None, product_times=None):
        cid = str(100 + mid)
        self.db.execute("""INSERT INTO ads_ai.cdreader_koc_drama
                        (story_id,institution_user_id,project_type,is_show,story_name,introduce,source_publish_time)
                        VALUES (?, 'scope', 2, ?, 'story', 'desc',?)""",
                        (cid, shown,launch.text_at(at) if raw is None and at else raw or ''))
        self.db.execute("""INSERT INTO ads_custom_source VALUES (
            ?, ?, 6, 'Moboreels', 2, 0, 'https://media.test/a.mp4', 'video', '', 'en', 350)""",
                        (mid, cid))
        self.db.executemany("INSERT INTO ads_drama_info VALUES (?, ?, ?)", [(cid, app, epoch) for epoch in product_times or []])

    def select_window(self, window):
        with patch('features.fb_video_publish.moboreels.institution_id', return_value='scope'):
            rows = self.repo.candidate_snapshot(dict(self.config, drama_launch_window_days=window)).candidates
        return [(int(row.material_id), row.deploy_time) for row in rows]

    def test_rolling_week_uses_social_time_ignoring_product_times(self):
        start = self.now - 7 * 86400
        self.story(1, start, product_times=[self.now])
        self.story(2, start+1, product_times=[start-86400,0])
        self.story(3, self.now)
        self.story(4, self.now+1, product_times=[start+1])
        self.story(5, 0, product_times=[self.now])
        self.story(6, 0, raw='not a date')
        self.story(7, start-1, product_times=[self.now])
        self.story(8, self.now, shown=0)
        self.assertEqual(self.select_window(7), [(2, start + 1), (3, self.now)])
        self.db.execute('DROP TABLE ads_drama_info')
        self.assertEqual(self.select_window(7), [(2, start + 1), (3, self.now)])

    def test_signed_window_includes_endpoints_and_freezes_future_epoch(self):
        end = self.now + 86400
        self.story(1, self.now - 1)
        self.story(2, self.now)
        self.story(3, end)
        self.story(4, end + 1)
        self.assertEqual(self.select_window('-1~0'), [(2, self.now), (3, end)])

    def test_unlimited_window_keeps_listed_story_without_epoch(self):
        self.story(1, 0)
        self.assertEqual(self.select_window(0), [(1, 0)])
