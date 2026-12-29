from unittest import TestCase
from unittest.mock import MagicMock, call
from features.pipeline_dispatch.core import DispatchStore


class WriterAcquisition(TestCase):
    def test_bounded_wait_only_on_media_acquisition(self):
        for op, media in [('x:POST:/2/media/upload/123/append',True),
                          ('x:POST:/2/tweets',False),('fb:post',False)]:
            store = DispatchStore.__new__(DispatchStore)
            conn = MagicMock()
            store.connect = MagicMock(return_value=conn)
            store._validate_claim = MagicMock(side_effect=ValueError('recheck'))
            with self.assertRaisesRegex(ValueError,'recheck'):
                store.begin_operation({},dict(operation=op))
            expected = [call('BEGIN IMMEDIATE')]
            if media:
                expected = [call('PRAGMA busy_timeout=20000')] + expected + [call('PRAGMA busy_timeout=10000')]
            self.assertEqual(conn.execute.call_args_list,expected)
            store._validate_claim.assert_called_once()
            conn.rollback.assert_called_once()
            conn.close.assert_called_once()
