import sys
from pathlib import Path
import unittest
from unittest import mock
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from features.x_tag_publish.account_ports import account_publishing_ports


class PortsTest(unittest.TestCase):
    def test_owner_pool_facts_do_not_open_owner_database_in_gateway(self):
        row = {'id': 48, 'auto_publish_sources': [], 'personal_pool_enabled': True}
        with mock.patch('features.x_tag_publish.account_ports.readonly', side_effect=OSError('tag pool offline')) as read:
            result = account_publishing_ports([row], 'templates', 'tag', read_templates=lambda _: [])
        self.assertEqual(result['items']['48'], [{'key':'personal_pool','label':'账号素材池'}])
        self.assertNotIn('账号素材池', result['unavailable'])
        read.assert_called_once_with('tag')

    def test_missing_owner_pool_fact_is_unknown_not_disabled(self):
        with mock.patch('features.x_tag_publish.account_ports.readonly', side_effect=OSError()):
            result = account_publishing_ports([{'id':48,'auto_publish_sources':[]}], 'templates','tag',read_templates=lambda _: [])
        self.assertIn('账号素材池', result['unavailable'])


if __name__ == '__main__':
    unittest.main()
