import sys
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'features'))
from ai_video_editing.runtime import Fault
from clip_batches import netshort_redirect as ns


class RedirectTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store=SimpleNamespace(path=Path(tmp.name)/'batches.sqlite3')
        self.media=dict(cid='123',material_id='456',task='at_abc')
        self.receipt=dict(url='https://dms.netshortpay.com/api/base/n/AbcDE12',id='7',request='r')

    def create(self,receipt=None,user='user',lane='x'):
        return ns.bind(self.store,user,self.media,lane,'acct',receipt or self.receipt)

    def test_bound_receipt(self):
        one=self.create()
        self.assertEqual(one,self.create())
        self.assertRegex(one['url'],r'^https://ai\.yingliangads\.com/n/[\w-]{16}$')
        self.assertNotEqual(one,self.create(user='other'))
        self.assertEqual(ns.resolve(self.store,one['url'].split('/')[-1]),self.receipt['url'])
        for receipt in (dict(self.receipt,id='9'),dict(self.receipt,url=self.receipt['url']+'1')):
            with self.assertRaises(Fault): self.create(receipt)
        with self.assertRaises(Fault): self.create(lane='fb')
        self.assertFalse(ns.resolve(self.store,'../batches.sqlite3'))

    def test_provider_only(self):
        for target in ('http://cps.videocps.com/test','https://cps.videocps.com@other.org/a',
                       'https://dms.netshortpay.com/go?url=bad','https://evil.example.org/r',
                       self.receipt['url']+'\nX-Bad: a','https://ai.yingliangads.com/m/123'):
            with self.assertRaises(Fault):self.create(dict(self.receipt,url=target))
        self.assertFalse(ns.safe_target('https://cps.videocps.com/abc/xyz?track=123'))
        self.assertFalse(ns.safe_target(self.receipt['url']+'?account=123'))

    def test_private_head_no_click(self):
        path='/n/'+self.create()['url'].split('/')[-1]
        h=Mock()
        h.server.coordinator.store=self.store
        h.command='HEAD'
        ns.redirect(h,path)
        h.send_response.assert_called_once_with(302)
        h.send_header.assert_any_call('Location',self.receipt['url'])
        h.headers={'User-Agent':'Twitterbot/1.0'}
        h.command='GET'
        ns.redirect(h,path)
        h.headers={'User-Agent':'Firefox'}
        ns.redirect(h,path)
        ns.redirect(h,path)
        with closing(sqlite3.connect(ns.database(self.store))) as db:
            self.assertEqual(db.execute('select automated,n from visits order by automated').fetchall(),[(0,2),(1,1)])
        h.reset_mock()
        ns.redirect(h,path+'x')
        h.send_response.assert_called_once_with(404)
