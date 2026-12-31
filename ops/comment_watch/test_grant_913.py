from unittest import TestCase
from unittest.mock import Mock,patch
import tempfile
from pathlib import Path
import grant_913 as g
import facebook as fb
import json,requests

class Test913(TestCase):
    def test_retry_after_seconds_date_and_invalid_value(self):
        client=g.Graph('test')
        self.addCleanup(client.c.close)
        response=Mock(ok=False,status_code=403)
        response.json.return_value={'error':{'code':4}}
        with patch.object(client.c,'request',return_value=response),patch.object(g,'ts',return_value=3600):
            for raw,expected in [(' 7200 ',7200),('Thu, 01 Jan 1970 02:30:00 GMT',5400),('invalid',0)]:
                response.headers={'Retry-After':raw}
                with self.assertRaisesRegex(g.Failure,'graph_403_4_0') as caught:client.api('me')
                self.assertEqual(getattr(caught.exception,'retry_after',0),expected)

    def test_only_verified_same_page(self):
        with tempfile.TemporaryDirectory() as td,patch.object(fb,'RECEIPTS',Path(td)):
            good=dict(page='1234',system_user=g.USER,business=g.BM,confirmed=True,observed=['MODERATE'],
                      probe={'read_ok':True},verified_at=45)
            for change in [dict(page='9999'),dict(system_user='bad'),dict(confirmed=False),dict(observed=[]),
                           dict(probe={'read_ok':False}),dict(revoked=True),{}]:
                (Path(td)/'1234.json').write_text(json.dumps(dict(good,**change)))
                self.assertEqual(fb.granted_at('1234'),0 if change else 45)
            self.assertEqual(fb.granted_at('9999'),0)

    def test_only_resolve_grant_for_eligible(self):
        env=dict(FB_AUTO_MYSQL_HOST='101.32.56.53',FB_AUTO_MYSQL_PORT='63350',
                 FB_AUTO_MYSQL_USER='read',FB_AUTO_MYSQL_PASSWORD='test')
        with patch.dict(fb.env,env),patch.object(fb,'grant',side_effect=lambda p:('913',100) if p!='9876' else None),patch.object(fb.subprocess,'run') as sql:
            sql.return_value.returncode=0
            sql.return_value.stdout=('1\n1234\t123\t6666\nop:913\t'+g.USER+'\t6162\n5678\toff:'+g.USER+'\t00\n').encode()
            result=fb.credentials_many(['1234','5678','9876'])
            self.assertEqual(result['1234'].delegate,'ab')
            self.assertEqual(list(result['1234'].values()),['ff'])
            self.assertIsNone(result['5678'].delegate)
            self.assertIsNone(result['9876'].delegate)

    def test_user_token_never_used_for_comment_operations(self):
        w=object.__new__(fb.Facebook)
        w.client=requests.Session();w.account='1234'
        w.creds=fb.Credentials()
        for seq in [[{'id':'wrong'}],[{'id':g.USER},{'id':'wrong','access_token':'p'}],
                    [{'id':g.USER},{'id':'1234','access_token':'p'}]]:
            w.creds.delegate='u'
            w.api=Mock(side_effect=seq)
            ok=w.resolve_grant()
            self.assertEqual(ok,seq[-1].get('id')=='1234')
            self.assertNotIn('Authorization',w.client.headers)
            self.assertNotIn('u',w.creds.values())
        self.assertEqual(w.creds[fb.OP913],'p')
        w.client.close()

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
        with tempfile.TemporaryDirectory() as td,patch.object(g,'ROOT',Path(td)),patch.object(g,'RECEIPTS',Path(td)),patch.object(g,'current',return_value=True),patch.object(g.time,'sleep'):
            marker=Path(td)/'restriction.json'
            marker.write_text('{}')
            with self.assertRaisesRegex(g.Failure,'paused'):
                g.one(gs,'1234',None,{'1234'},{'1234'},False)
            gs['1'].api.assert_not_called()
            marker.unlink()
            for _ in range(2):
                self.assertFalse(g.one(gs,'1234',None,{'1234'},{'1234'},False)['confirmed'])
            gs['1'].api.assert_called_once()
            self.assertEqual(gs['1'].api.call_args.kwargs['tasks'],'MODERATE')
            gs['379'].api.assert_not_called()
            with self.assertRaises(g.Failure):g.one(gs,'1235',None,{'1235'},{'1234'},False)
