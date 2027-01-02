import unittest
from unittest.mock import Mock, patch

from features.mobo_picker_ids import expand
from features.fb_video_publish.gateway import picker_query
from features.x_video_publish.sources import SourceRepository


class PickerTests(unittest.TestCase):
    def setUp(self):
        self.db = Mock(schema="kunlunads_dev")
        self.db.select.return_value = [{"mid":"9509793","filename":"title#6077871#v1"}]

    def test_ids(self):
        self.assertEqual(expand(self.db, ['6077871','9']), ['9','9509793'])
        sql, params = self.db.select.call_args.args
        self.assertNotIn('6077871', sql)
        self.assertEqual(params[0], '#(6077871|9)#')
        self.assertIn('s.is_delete=0', sql)
        self.assertEqual(expand(self.db, ['6077871'], keep_all=True), ['6077871','9509793'])

    def test_collision(self):
        self.db.select.return_value.extend([{'mid':'6077871','filename':None},
                                           {'mid':'99','filename':'#6077871#'}])
        self.assertEqual(expand(self.db, ['6077871']), ['6077871','9509793','99'])

    def test_bound(self):
        for val in [['1|2'], ['9'] * 201, []]:
            with self.assertRaises(ValueError):
                expand(self.db, val)
        self.db.select.assert_not_called()

    def test_fb(self):
        for q in [{'catalog':'moboreels','q':'title'},{'q':'6077871'}]:
            self.assertEqual(picker_query({}, q), q)
        with patch('features.fb_video_publish.runtime_source.GatedReadOnlyMySQL', return_value=self.db):
            result = picker_query(dict(ADMIN_MAPPING_MYSQL_USER='test',ADMIN_MAPPING_MYSQL_PASSWORD='test'),
                                  dict(catalog='moboreels',q='6077871，9 9',language='en'))
            self.assertEqual(result,dict(catalog='moboreels',q='9,9509793',language='en'))

    def test_x(self):
        repo = SourceRepository(self.db)
        with patch.object(repo, '_read_exact_bundle', return_value=([], {})) as read:
            repo.listing(dict(product='moboreels',q='6077871',language='en'))
            sql, params = read.call_args.args
            self.assertIn('社媒moboreel', sql)
            self.assertIn('s.language', sql)
            self.assertEqual(params, ['9509793','en'])
