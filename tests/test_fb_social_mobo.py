"""Coverage for social MoboReels in FB template material pools."""
import unittest
from unittest.mock import patch
from features import publish_candidate_pool as pool
from features.material_products import SOCIAL_MOBO, selected
from features.fb_auto_posts import mobo_paid_metrics, upcoming
from features.fb_auto_posts.validation import normalize_template_payload, ValidationError
from tests import test_fb_mobo_launch_window as fixture


class SocialMoboTests(unittest.TestCase):
    def setUp(self):
        self.f = fixture.MoboLaunchWindowTests()
        self.f.setUp()
        self.addCleanup(self.f.doCleanups)
        for mid in (1, 2, 3):
            self.f.story(mid, self.f.now)
        self.f.db.execute("UPDATE ads_custom_source SET product=? WHERE id<=2", (SOCIAL_MOBO,))
        self.f.db.execute("UPDATE ads_custom_source SET product='Dramawave' WHERE id=3")
        self.f.db.execute("UPDATE ads_custom_source SET language='jp' WHERE id=2")
        self.f.db.execute("UPDATE ads_ai.cdreader_koc_drama SET lang_id=9 WHERE story_id='102'")
        self.cfg = dict(self.f.config, material_products=['Moboreels','Moboshort',SOCIAL_MOBO])

    def resolve(self, config, ids):
        return pool.resolve(pool.normalize(dict(kind='material', ids=ids)), None,
                            self.f.repo.mysql.select, 'main', selected(config))

    def items(self, language='en', ids=('1','2','3')):
        frozen = self.resolve(self.cfg, list(ids))
        self.assertFalse(pool.allowed_content(frozen, catalog='dramawave'))
        hit = dict(catalog='moboreels', candidate_pool=frozen, material_ids=list(ids),
                   content_ids=pool.allowed_content(frozen, catalog='moboreels'))
        cfg = dict(self.cfg, hit_drama_publish=hit, language=language)
        with patch('features.fb_video_publish.moboreels.institution_id', return_value='scope'):
            return [r.material_id for r in self.f.repo.candidate_snapshot(cfg).candidates]

    def test_exact_id_and_japanese_alias(self):
        self.assertEqual(self.items(), ['1'])
        self.assertEqual(self.items('ja'), ['2'])
        self.assertEqual(self.items('en', ('2',)), [])
        self.assertFalse(self.items('ko'))

    def test_only_selected_products(self):
        with self.assertRaises(ValueError):
            self.resolve(self.f.config, ['1'])
        self.assertTrue(mobo_paid_metrics.priority(self.cfg))
        self.assertTrue(upcoming.enabled(dict(self.cfg, material_products=[SOCIAL_MOBO],
                                              drama_launch_window_days='-1~0')))

    def test_story_must_be_live_and_in_social_catalog(self):
        for expression in ['is_show=0', 'project_type=1', "institution_user_id='outside'", 'lang_id=9']:
            with self.subTest(expression=expression):
                self.f.db.execute('SAVEPOINT rowtest')
                self.f.db.execute("UPDATE ads_ai.cdreader_koc_drama SET "+expression+" WHERE story_id='101'")
                self.assertFalse(self.items())
                self.f.db.execute('ROLLBACK TO rowtest')
                self.f.db.execute('RELEASE rowtest')

    def test_cannot_select_dramawave_link(self):
        cfg=dict(self.cfg, message_template='{{url}}', name='Mobo', group_ids=['63'],
                 video_template='original', drama_rule={}, schedule={})
        with self.assertRaisesRegex(ValidationError, 'm_url'):
            normalize_template_payload(cfg)
