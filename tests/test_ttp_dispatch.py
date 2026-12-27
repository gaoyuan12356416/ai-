import unittest
from features.tt_promotion.dispatch import admission, START, END
from unittest.mock import Mock

class Dispatch(unittest.TestCase):
    def gate(self,lane='1',busy=()):
        db=Mock()
        db.execute.return_value=busy
        return admission(db,END,lane)
    def row(self,at=END):
        return dict(id=1,account_id='100',publish_id='',unknown_outcome=0,scheduled_at_utc=at)
    def test_pause_boundaries(self):
        for at in [START,'2026-12-26T15:59:59+00:00']:
            for phase in ('selection','prepare','publish'):
                self.assertFalse(self.gate()(self.row(at),phase))
        self.assertTrue(self.gate()(self.row(),'selection'))
    def test_only_reconcile_old_submissions(self):
        for row in (dict(self.row(START),publish_id='sent'),dict(self.row(),unknown_outcome=1)):
            self.assertFalse(self.gate()(row,'publish'))
            self.assertFalse(self.gate()(row,'reconcile'))
            self.assertTrue(self.gate('receipts')(row,'reconcile'))
            self.assertFalse(self.gate('receipts')(row,'selection'))
    def test_independent_accounts(self):
        gate=self.gate(busy=[dict(self.row(),id=2)])
        self.assertFalse(gate(self.row(),'prepare'))
        self.assertTrue(gate(dict(self.row(),account_id='101'),'prepare'))

class Batch(unittest.TestCase):
    def test_material_scope_and_window(self):
        from features.tt_auto_posts.repositories import ReadOnlyMySQLRepository
        repo = ReadOnlyMySQLRepository(Mock())
        repo._stream_select = Mock(return_value=[])
        repo.list_material_rows(content_id='a', language='en', extra_contents=('b','c'), created_since=123)
        sql,params = repo._stream_select.call_args.args
        self.assertEqual(sql.count('%s'),len(params))
        self.assertIn('s.data_source_id IN (%s,%s,%s)',sql)
        self.assertEqual(params[1:4],('a','b','c'))
        self.assertEqual(params[-1],123)
        self.assertIn('s.is_delete=%s',sql)
        self.assertIn('s.created_at>=FROM_UNIXTIME(%s)',sql)
        repo.list_drama_rows(language='en', now_epoch=120000, promotion_content='abc')
        sql,params = repo._stream_select.call_args.args
        self.assertIn('i.drama_status=3',sql)
        self.assertIn('i.release_status=%s',sql)
        self.assertIn('i.content_id=%s',sql)
        self.assertEqual(params[-1],'abc')
