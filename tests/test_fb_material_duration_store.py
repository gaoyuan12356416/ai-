import unittest
from unittest.mock import patch, Mock
from features import material_duration as store
from features.fb_auto_posts.repositories import with_measured_durations
from tests import test_fb_social_mobo as social


class Fallback(unittest.TestCase):
    def setUp(self):
        self.f=social.SocialMoboTests()
        self.f.setUp()
        self.addCleanup(self.f.doCleanups)
        self.db=self.f.f.db
        self.exe=self.db.execute
        self.mid='1'
        store._MISS.clear()

    def test_actual_query_unknown_and_limits(self):
        self.exe("update ads_custom_source set video_duration=0 where id=1")
        with patch.object(store,'request',return_value={'values':[345.5]}):
            self.assertEqual(self.f.items(),['1'])
            self.assertFalse(self.f.items('ja',('1',)))
            self.exe("update ads_custom_source set video_duration=1 where id=1")
            self.assertFalse(self.f.items())
            self.exe("update ads_custom_source set video_duration=null where id=1")
            self.assertEqual(self.f.items(),['1'])
        with patch.object(store,'request',return_value={'values':[6700]}):
            self.assertFalse(self.f.items())
        with patch.object(store,'request',return_value={}):
            self.assertFalse(self.f.items())
        self.exe("update ads_custom_source set video_duration=350 where id=1")
        with patch.object(store,'request',side_effect=AssertionError("must use catalog")):
            self.assertEqual(self.f.items(),['1'])

    def test_probe_only_when_needed_on_given_ids(self):
        repo=Mock()
        repo.duration_probe.return_value=604.2
        a=dict(material_id='3',media_url='https://ads-ai-1306474899.cos.ap-hongkong.myqcloud.com/x.mp4',video_duration=0)
        with patch.object(store,'request',return_value={}) as call:
            self.assertEqual(with_measured_durations(repo,[a],{})[0],a)
            self.assertEqual(with_measured_durations(repo,[a],{'material_ids':['2']})[0],a)
            repo.duration_probe.assert_not_called()
            r=with_measured_durations(repo,[a],{'material_ids':['3']})[0]
            self.assertEqual(r['video_duration'],604.2)
            repo.duration_probe.assert_called_once()
            self.assertEqual(call.call_args.args[0]['action'],'save')
            self.assertNotIn('https',str(call.call_args))
