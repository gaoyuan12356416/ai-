"""Check that reducing read traffic never bypasses Page identity or repeats writes."""
from concurrent.futures import Future, ThreadPoolExecutor
from unittest import TestCase
from unittest.mock import Mock, patch

import requests

import facebook as fb
from engine import Fault
import xnet


class TestBatchGrants(TestCase):
    def batch(self):
        data={}
        for page,actor,token in (("1111","1","one"),("2222","1","one"),("3333","248","two"),
                                 ("4444","1","renewed"),("5555",None,None)):
            c=data[page]=fb.Credentials()
            c.actor=actor
            c.delegate=token
            c.verified_at=120
        with patch.object(fb,"credentials_many",return_value=data):
            return fb.scan_credentials(list(data))

    def worker(self,account,batch,api):
        worker=object.__new__(fb.Facebook)
        worker.account=account
        worker.client=requests.Session()
        self.addCleanup(worker.client.close)
        worker.api=api
        worker.creds=batch[account]
        return worker

    def test_same_operator_and_batch_only(self):
        data=self.batch()
        for p in ("3333","4444","5555"):self.assertIsNone(data[p].group)
        self.assertIsNot(self.batch()["1111"].group,data["1111"].group)
        api=Mock(side_effect=[{"id":fb.TARGETS["1"].graph},
            {"1111":{"id":"1111","access_token":"a"},"2222":{"id":"2222","access_token":"b"}}])
        workers=[self.worker(p,data,api) for p in ("1111","2222")]
        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(list(pool.map(lambda w:w.resolve_grant(),workers)),[True,True])
        self.assertEqual(api.call_count,2)
        self.assertEqual(api.call_args.kwargs["ids"],"1111,2222")
        self.assertEqual([w.creds[w.grant_key] for w in workers],["a","b"])
        self.assertTrue(all(w.grouped and "Authorization" not in w.client.headers for w in workers))
        self.assertEqual(data["1111"].group.results,{})

    def test_inaccessible_page_isolated(self):
        data=self.batch()
        api=Mock(side_effect=[{"id":fb.TARGETS["1"].graph},Fault("http_400:10"),Fault("http_400:10"),
                              {"id":"2222","access_token":"b"}])
        with self.assertRaisesRegex(Fault,"http_400:10"):self.worker("1111",data,api).resolve_grant()
        sibling=self.worker("2222",data,api)
        self.assertTrue(sibling.resolve_grant())
        self.assertEqual(sibling.creds[sibling.grant_key],"b")
        self.assertFalse(sibling.grouped)

    def test_limit_no_fan_out_or_other_token(self):
        data=self.batch()
        def read(path,**opts):
            if path=="me":return {"id":fb.TARGETS["1"].graph}
            workers[0].limited=True
            raise Fault("http_403:4")
        api=Mock(side_effect=read)
        workers=[self.worker(p,data,api) for p in ("1111","2222")]
        for w in workers:
            w.creds["other"]="another"
            with self.assertRaisesRegex(Fault,"http_403:4"):w.resolve_grant()
            self.assertTrue(w.limited)
            self.assertNotIn("Authorization",w.client.headers)
        self.assertEqual(api.call_count,2)

    def test_operator_page_and_returned_token_identity(self):
        data=self.batch()
        api=Mock(return_value={"id":"not-the-owner"})
        for p in ("1111","2222"):
            with self.assertRaisesRegex(Fault,"operator_mismatch"):self.worker(p,data,api).resolve_grant()
        api.assert_called_once_with("me",fields="id")
        data=self.batch()
        api=Mock(side_effect=[{"id":fb.TARGETS["1"].graph},
             {"1111":{"id":"2222","access_token":"bad"},"2222":{"id":"2222","access_token":"b"}},
             {"id":"1111"}])
        self.assertFalse(self.worker("1111",data,api).resolve_grant())
        self.assertFalse(data["1111"])
        w=self.worker("2222",data,api)
        w.info=Future()
        w.info.set_result(data)
        w.pos={};w.start=90
        w.posts=Mock()
        with self.assertRaisesRegex(Fault,"page_mismatch"):w.login()
        w.posts.assert_not_called()


class TestXRead(TestCase):
    @patch.object(xnet.time,"sleep")
    @patch.object(xnet,"pace_search")
    def test_same_url_paging_and_budget(self,pace,sleep):
        w=object.__new__(xnet.X)
        for reason in ("http_503:api","ConnectionError","ReadTimeout"):
            w.request=Mock(side_effect=[Fault(reason),{"data":[]}])
            self.assertEqual(w.read("tweets/search/recent",params={"next_token":"keep"}),{"data":[]})
            self.assertEqual(w.request.call_args_list[0],w.request.call_args_list[1])
        self.assertEqual(pace.call_count,6)
        w.request=Mock(side_effect=Fault("ConnectionError"))
        with self.assertRaises(Fault):w.read("users/me")
        self.assertEqual(w.request.call_count,2)

    def test_no_retry_on_refusals_or_uncertainty(self):
        w=object.__new__(xnet.X)
        for err in (Fault("http_429:api"),Fault("http_403:api"),Fault("http_401:api"),Fault("ReadTimeout",True)):
            w.request=Mock(side_effect=err)
            with self.assertRaises(Fault):w.read("tweets")
            w.request.assert_called_once()
