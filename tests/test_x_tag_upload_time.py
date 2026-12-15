"""Real template rules, source SQL, Mobo selection, and an in-memory reservation."""
from datetime import datetime, timezone
import os
import re
import sqlite3
import unittest
from unittest.mock import patch

from features import material_upload_time as uploads
from features.material_products import SOCIAL_MOBO
from features.x_auto_posts.publisher import selector_rules
from features.x_auto_posts.repositories import ReadOnlyMySQLRepository
from features.x_auto_posts.selector import NoEligibleMaterial, SelectionRules
from features.x_auto_posts.validation import ValidationError, normalize_template_payload
from features.x_posts.selector import DramawaveCandidateSelector
from features.x_tag_publish.selection import ProfileSelector
from scripts.test_x_auto_post_selector import FakePublishedHistory, FakeStore, FakeValidator, request, rules
from scripts.test_x_auto_post_validation import valid_payload


NOW = datetime(2026, 12, 15, 8, 30, tzinfo=timezone.utc)
START = int(datetime(2026, 12, 14, 16, tzinfo=timezone.utc).timestamp())
MINUTE = {'start': '2026-12-15T00:00', 'end': '2026-12-15T00:00'}


class TemplateTest(unittest.TestCase):
    def normalize(self, upload):
        raw = valid_payload(material_products=['社媒MoboReel', SOCIAL_MOBO, 'MoboShort'])
        raw['material_rule']['upload_time'] = upload
        return normalize_template_payload(raw)

    def test_saved_rules_reopen_and_old_templates_remain_unrestricted(self):
        legacy = normalize_template_payload(valid_payload())
        self.assertNotIn('upload_time', legacy['material_rule'])
        self.assertEqual(self.normalize(None)['material_rule'], legacy['material_rule'])
        for window in (MINUTE, {'end': MINUTE['end']}, {'start': MINUTE['start']}, {'recent_days': 3}):
            config = self.normalize(window)
            self.assertEqual(config['material_products'], [SOCIAL_MOBO, 'Moboshort'])
            frozen = SelectionRules.from_mapping(selector_rules(config).as_dict())
            self.assertEqual(frozen.material.upload_time, window)
            self.assertEqual(frozen.material_window_days, 30)

    def test_invalid_time_does_not_broaden_selection(self):
        for value in ([], True, {'start': '2026-02-30T01:01'}, {'end': '2026-12-01T24:00'},
                      {'start': '2026-12-10T15:00', 'end': '2026-12-10T14:59'},
                      {'recent_days': 0}, {'recent_days': True}, {'days': 5}, dict(MINUTE, recent_days=2)):
            with self.subTest(value=value), self.assertRaises(ValidationError):
                self.normalize(value)

    def test_minute_edges_one_sided_and_rolling(self):
        self.assertEqual(uploads.bounds(MINUTE, 0), (START, START + 60))
        self.assertEqual(uploads.bounds({'start': MINUTE['start']}, 0), (START, None))
        self.assertEqual(uploads.bounds({'end': MINUTE['end']}, 0), (None, START + 60))
        self.assertTrue(uploads.matches(None, None))
        window = uploads.bounds({'recent_days': 1}, START)
        self.assertEqual([uploads.matches(window, t) for t in
                          (None, START-86401, START-86400, START, START+1)], [False, False, True, True, False])


@patch.dict(os.environ, MOBOREELS_INSTITUTION_USER_ID='fixture')
class CatalogTest(unittest.TestCase):
    def setUp(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.row_factory = sqlite3.Row
        db.create_function('UNIX_TIMESTAMP', 1, lambda seconds: seconds)
        db.execute("ATTACH ':memory:' AS ads_ai")
        db.execute('CREATE TABLE ads_ai.cdreader_koc_drama(institution_user_id,project_type,is_show,'
                   'lang_id,story_id,story_name,source_publish_time)')
        db.execute("INSERT INTO ads_ai.cdreader_koc_drama VALUES('fixture',2,1,9,'100','Test',0)")
        db.execute('CREATE TABLE ads_custom_source(id,product COLLATE NOCASE,language,created_at,'
                   'data_source_id,data_source,type,is_delete,url,name,video_duration,tag_name)')
        db.executemany("INSERT INTO ads_custom_source VALUES(?,?,?,?,'100',6,2,0,'https://test.example/v','A',60,'')",
                       [(1,SOCIAL_MOBO,'ja',START-1), (2,'Moboreels','ja',START),
                        (3,SOCIAL_MOBO,'jp',START+59), (4,SOCIAL_MOBO,'ja',START+60),
                        (5,SOCIAL_MOBO,'ja',None), (6,SOCIAL_MOBO,'en',START)])
        self.paid = []
        def query(sql, args):
            self.assertEqual(sql.count('%s'), len(args))
            if 'ads_custom_source_insight' in sql:
                self.assertIn(SOCIAL_MOBO, args)
                return self.paid
            sql = re.sub(r'FORCE INDEX\s*\(\w+\)', '', sql).replace('%s', '?')
            return [dict(r) for r in db.execute(sql, args)]
        self.source = ReadOnlyMySQLRepository(lambda: None, schema='main')
        self.source._stream_select = query
        self.ledger = FakeStore()
        self.selector = ProfileSelector(self.source, None, FakePublishedHistory(), self.ledger,
            material_validator=FakeValidator(overrides=dict(content_id='100', material_language='ja')))

    def req(self, products=(SOCIAL_MOBO,), **material):
        return request(rules(material_products=products, drama={'resource_types': []},
                             material=dict(upload_time=MINUTE, **material)), language='ja', now=NOW)

    def test_social_only_selects_jp_in_last_second_and_freezes_original_identity(self):
        req = self.req()
        result = self.selector.preview(req)
        self.assertEqual((result.drama.catalog, result.material.source.material_id), ('moboreels', '3'))
        self.assertFalse(self.ledger.reserve_calls)
        self.selector.select_and_reserve(req)
        saved = self.ledger.reserve_calls[0]['selection_snapshot']
        self.assertEqual(saved['rules']['material']['upload_time'], MINUTE)
        self.assertEqual(saved['material']['uploaded_at'], START+59)
        self.assertEqual(saved['material']['product'], SOCIAL_MOBO)

    def test_multiselect_keeps_matching_sibling_and_spend_constraint(self):
        self.assertEqual(self.selector.preview(self.req([SOCIAL_MOBO, 'Moboreels'])).material.source.material_id, '2')
        with self.assertRaises(NoEligibleMaterial):
            self.selector.preview(self.req(spend={'min': '200'}))
        self.paid.append(dict(content_id='100', material_id='3', spend='200', af_revenue0='0'))
        self.assertEqual(self.selector.preview(self.req(spend={'min': '200'})).material.source.material_id, '3')

    def test_catalog_time_filter_and_blank_time_behavior(self):
        def ids(scope):
            return [r.material_id for r in self.source.list_material_rows(content_id='100', language='ja',
                    products=[SOCIAL_MOBO], upload_bounds=uploads.bounds(scope, int(NOW.timestamp())))]
        self.assertEqual(ids(None), ['1','3','4','5'])
        self.assertEqual(ids({'end': MINUTE['end']}), ['1','3'])
        self.assertEqual(ids({'start': MINUTE['start']}), ['3','4'])
        self.assertEqual(ids({'recent_days': 1}), ['1','3','4'])

    def test_strict_hydration_reads_only_provider_story(self):
        strict = DramawaveCandidateSelector.__new__(DramawaveCandidateSelector)
        strict._pool_material_rows = lambda *a, **kw: [dict(material_id='3', product=SOCIAL_MOBO,
            material_type=2, material_is_deleted=0, material_language='jp', content_id='100',
            material_url='https://test.example/v', material_name='Test', video_duration=60)]
        with patch('features.x_posts.moboreels.story_metadata', return_value=dict(
                drama_name='Test', description='Synopsis', language='ja', labels=['Moboreels'])) as lookup:
            candidate = strict._pool_candidate('3','2026-12-14')
        lookup.assert_called_once_with('100')
        self.assertEqual(candidate['source_provider'], 'moboreels')
