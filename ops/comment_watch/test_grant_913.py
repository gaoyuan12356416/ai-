from unittest import TestCase
from unittest.mock import Mock,patch
import tempfile
from pathlib import Path
import grant_913 as g

class Test913(TestCase):
    def test_bm_restrictions(self):
        from batch_913 import restriction
        for error in ('graph_400_368_1390008','graph_429_0_0','graph_403_613_0'):
            self.assertTrue(restriction(error))
        for error in ('graph_400_10_0','graph_400_100_0','transport_ReadTimeout'):
            self.assertFalse(restriction(error))

    def test_additive(self):
        self.assertEqual(g.tasks_for([]),['MODERATE'])
        self.assertEqual(g.tasks_for(['ANALYZE','MODERATE']),['ANALYZE','MODERATE'])
    def test_different_admin_results(self):
        a,b=Mock(),Mock()
        a.tasks.return_value=[]
        b.tasks.return_value=['ANALYZE']
        with self.assertRaises(g.Failure):g.pair({'1':a,'76':b},'1234')
    def test_do_not_replay(self):
        gs={k:Mock() for k in ['1','76','379']}
        gs['1'].pages.return_value=[dict(id='1234')]
        gs['1'].tasks.return_value=gs['76'].tasks.return_value=[]
        gs['1'].api.side_effect=g.Failure('transport_ReadTimeout')
        with tempfile.TemporaryDirectory() as td,patch.object(g,'RECEIPTS',Path(td)),patch.object(g,'current',return_value=True),patch.object(g.time,'sleep'):
            for _ in range(2):
                self.assertFalse(g.one(gs,'1234',None,{'1234'},{'1234'},False)['confirmed'])
            gs['1'].api.assert_called_once()
            self.assertEqual(gs['1'].api.call_args.kwargs['tasks'],'MODERATE')
            gs['379'].api.assert_not_called()
            with self.assertRaises(g.Failure):g.one(gs,'1235',None,{'1235'},{'1234'},False)
