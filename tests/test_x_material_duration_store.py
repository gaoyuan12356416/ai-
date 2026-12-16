import unittest
from unittest.mock import patch, Mock
from decimal import Decimal
from features import material_duration as store
from features.x_auto_posts.repositories import ReadOnlyMySQLRepository
from features.x_tag_publish.selection import fill_requested_durations
from features.material_products import SOCIAL_MOBO


class Fallback(unittest.TestCase):
    def setUp(self):
        self.repo=ReadOnlyMySQLRepository(lambda:None)
        store._MISS.clear()
        self.row=dict(material_id='6', content_id='72',language='en',product=SOCIAL_MOBO,
                      material_type=2,is_delete=0,media_url='https://media.test/a.mp4',
                      material_name='example',video_duration=None,data_source=6)
        self.repo._stream_select=Mock(return_value=[self.row])

    def rows(self):
        return self.repo.list_material_rows(content_id='72',language='en',products=(SOCIAL_MOBO,))

    def test_fallback_in_source_query(self):
        for empty in [None,0]:
            self.row['video_duration']=empty
            with patch.object(store,'request',return_value={'values':[635.86]}):
                self.assertEqual(self.rows()[0].video_duration,Decimal('635.86'))
        self.assertIn('s.video_duration IS NULL',self.repo._stream_select.call_args.args[0])
        self.row['video_duration']=660
        with patch.object(store,'request',side_effect=AssertionError('must use original')):
            self.assertEqual(self.rows()[0].video_duration,Decimal('660'))

    def test_scoped_probe(self):
        with patch.object(store,'request',return_value={}) as req:
            rows=self.rows()
            self.assertEqual(rows[0].video_duration,0)
            with patch('features.x_posts.source_duration.probe_source_metadata_duration',return_value=772.22) as probe:
                actual=fill_requested_durations(rows)
                self.assertEqual(actual[0].video_duration, Decimal('772.22'))
                probe.assert_called_once()
                self.assertEqual(req.call_args.args[0]['action'],'save')
                self.assertNotIn('https',str(req.call_args))
                self.assertEqual(fill_requested_durations(actual),actual)
                probe.assert_called_once()

    def test_unavailable_source_stays_zero(self):
        with patch.object(store,'request',return_value={}), patch(
             'features.x_posts.source_duration.probe_source_metadata_duration',side_effect=TimeoutError):
            self.assertEqual(fill_requested_durations(self.rows())[0].video_duration,0)
