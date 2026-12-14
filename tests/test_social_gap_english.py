import unittest
from unittest.mock import Mock, patch

from features.socialkit_gap_alert import digest, english


class EnglishTitleTests(unittest.TestCase):
    def test_ids_series_editions_and_conflicts(self):
        reader = Mock()
        reader.records.side_effect = [
            [dict(batch=0, id=i, code=k) for i, k in [('Ab', '1'), ('ab', '2'), ('other', '3'),
                                                      ('mix', '1'), ('mix', '2'), ('z', '0')]],
            [dict(batch=0, code=k, name=n) for k, n in [('1', 'One'), ('1', ' One (Dubbed) '),
                                                        ('2', 'Two'), ('2', 'Different'), ('3', 'Other')]]]
        result = english.english_titles(reader, {'Ab', 'ab', 'mix', 'z', 'none'})
        self.assertEqual(result['Ab']['drama_english_name'], 'One')
        self.assertEqual(result['ab']['drama_english_status'], 'ambiguous')
        self.assertEqual(result['mix']['drama_english_status'], 'ambiguous')
        self.assertEqual(result['z']['drama_english_status'], 'missing')
        self.assertEqual(result['none']['drama_english_status'], 'missing')
        self.assertNotIn('other', result)
        self.assertIn("language='en'", reader.records.call_args.args[0][0])

    def test_batch_and_empty(self):
        reader = Mock()
        reader.records.return_value = []
        self.assertEqual(english.english_titles(reader, set()), {})
        reader.records.assert_not_called()
        ids = {str(i) for i in range(679)}
        self.assertEqual(set(english.english_titles(reader, ids)), ids)
        self.assertEqual(len(reader.records.call_args.args[0]), 7)

    @patch.object(english, 'GatedReader', side_effect=RuntimeError('private'))
    @patch('builtins.print')
    def test_lookup_failure_is_display_only(self, output, _):
        row = dict(drama='ID', own_revenue_cents=123, state='no_confirmed_publication')
        original = dict(row)
        english.add_english_titles({'events': [row]}, {})
        self.assertEqual(row, dict(original, drama_english_name='', drama_english_status='unavailable'))
        self.assertNotIn('private', str(output.call_args))

    def test_escaped_cell_and_financial_alignment(self):
        event = dict(platform='youtube', drama='ID', drama_name='原名', drama_english_name='<i>A & B</i>',
                     history_success_count=0, state='no_confirmed_publication',
                     own_revenue_cents=50, socialkit_revenue_cents=200, own_iaa_cents=11, socialkit_iaa_cents=22)
        report = dict(events=[event], date='2026-12-14', pending=[], errors={},
                      collected_at='2026-12-14T03:46:00Z', socialkit=dict(version='s', source_updated_at=''))
        html = digest.render_html(report)
        self.assertIn('<th>剧名</th><th>英文剧名</th><th>剧目 ID</th>', html)
        self.assertIn('<td>原名</td><td>&lt;i&gt;A &amp; B&lt;/i&gt;</td><td>ID</td>', html)
        self.assertIn('$2.00（IAA $0.22）</td><td class="number">$0.50（IAA $0.11）', html)
        self.assertIn('$1.50</td><td class="number">25.00%', html)
        event.update(own_iaa_complete=False)
        event.pop('drama_english_name')
        html = digest.render_html(report)
        self.assertIn('暂无英文名', html)
        self.assertIn('待核实</td><td class="number">待核实', html)
