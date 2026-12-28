"""All integration fixtures are local. These tests never contact a provider or write production data."""
import datetime as dt
import json
import tempfile
import threading
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import requests

from gateway import Gateway, Invalid, Upstream, parse, configured
from ledger import Ledger, account_key, digest
from server import Handler, Server, PREFIX

STORY = dict(story_id='10123', star_user_id='post-1', star_name='developer')
MEDIA = dict(nickname='Example', platform_link='https://www.facebook.com/55555', platform_type=3,
             star_user_id='publisher')
PERIOD = dict(begin_time=1795000000000, end_time=1795000300000, status=-1)
AD = dict(date='2026-12-26')


def promotion(code='A012CD'):
    return dict(code=200, data=dict(story_id=10123, project_type=2, koc_code=code,
                                    deep_link='https://www.moboreels.com/story/'+code,
                                    home_link='https://www.moboreels.com/home/'+code))


def registration():
    return dict(code=200, data=dict(id=2134, project_type=2, nickname='Example', platform_type=3,
                                    platform_link=MEDIA['platform_link']))


class Fake:
    def __init__(self):
        self.calls = []
        self.reply = promotion()
        self.fn = None

    def _post(self, path, payload, request_id, read_timeout):
        self.calls.append((path, payload, request_id))
        response = self.fn(path, payload) if self.fn else self.reply
        return SimpleNamespace(status_code=200, json=lambda: response)


class Cases(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.ledger = Ledger(self.root, 'org')
        self.fake = Fake()
        self.g = Gateway(self.ledger, self.fake)

    def create(self, **kw):
        return self.g.dispatch('getcodeinfo', dict(STORY, **kw))

    def test_actual_signer_contract(self):
        import hashlib
        g = configured(self.root, 'org', 'Test-Fixture', ())
        def capture(url, headers, json, timeout, allow_redirects):
            self.assertEqual(url, 'https://kocapi-cn.cdreader.com/api/story/getlist')
            self.assertFalse(allow_redirects)
            self.assertEqual(set(headers), {'reqid','sign','timestamp','instuserid'})
            values = [headers[n] for n in ('reqid', 'timestamp','instuserid')] + ['Test-Fixture']
            self.assertEqual(headers['sign'], hashlib.sha256('_'.join(values).lower().encode()).hexdigest())
            self.assertEqual(json['project_type'], 2)
            return SimpleNamespace(status_code=200, json=lambda: dict(code=200,data={'total':0,'list':[]}))
        g.provider.http = SimpleNamespace(post=capture)
        self.assertEqual(g.dispatch('getlist',{})[0],200)

    def test_contract(self):
        for a, p in [('getlist',{'project_type':1}), ('getlist',{'url':'https://example.org'}),
                     ('getlist',{'page_size':101}), ('getepislist',{'story_id':'1'}),
                     ('getcodeinfo',dict(STORY,star_user_id='x'*33)),
                     ('getorder',dict(PERIOD,end_time=PERIOD['begin_time']+31*86400000)),
                     ('getadlist',{'date':'2026-02-31'}), ('getorder',dict(PERIOD,status=True)),
                     ('addplatformaccount',dict(MEDIA,platform_link='https://example.org/abc'))]:
            with self.assertRaises(Invalid):
                parse(a,p)
        self.assertFalse(self.fake.calls)

    def test_catalog_and_episodes(self):
        self.fake.reply = dict(code=200,data=dict(total=1,list=[dict(story_id=1,secret='omit')]))
        self.assertEqual(self.g.dispatch('getlist',{})[1]['data']['list'],[dict(story_id=1)])
        self.fake.reply = dict(code=200,data=[dict(epis_no=1,epis_url='example',secret='omit')])
        self.assertEqual(self.g.dispatch('getepislist',dict(story_id='1',lang_id=1))[1]['data'],
                         [dict(epis_no=1,epis_url='example')])

    def test_recommend_page(self):
        params = dict(project_type=2, query_date='2026-12-28', page_index=2, page_size=1)
        row = dict(story_id='10123', story_name='Example', lang_id=1, recommend_time=None,
                   recommend_grade='A', recommend_reason=None, recommend_remark=None,
                   tags='drama', sort=2)
        self.fake.reply = dict(code=200, data=dict(total=18, list=[dict(row, institution_user_id='omit')],
                                                   other='omit'))
        status, result = self.g.dispatch('recommend', params)
        self.assertEqual((status, result['code']), (200, 200))
        self.assertEqual(result['data'], dict(total=18, list=[row]))
        self.assertEqual(self.fake.calls[0][:2], ('/api/story/recommend', params))
        with self.ledger.db() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM operations').fetchone()[0], 0)

    def test_recommend_default_day_and_empty(self):
        tz = dt.timezone(dt.timedelta(hours=8))
        before = dt.datetime.now(tz).date().isoformat()
        self.fake.reply = dict(code=200, data=dict(total=0, list=[]))
        self.assertEqual(self.g.dispatch('recommend', {})[1]['data'], dict(total=0, list=[]))
        payload = self.fake.calls[0][1]
        self.assertIn(payload['query_date'], (before, dt.datetime.now(tz).date().isoformat()))
        self.assertEqual(payload, dict(project_type=2, page_index=1, page_size=10,
                                       query_date=payload['query_date']))

    def test_recommend_errors(self):
        for bad in [{'project_type':1}, {'query_date':'2026-02-29'}, {'query_date':'20261228'},
                    {'query_date':None}, {'page_index':0}, {'page_size':101}, {'page_index':True},
                    {'date':'2026-12-28'}, {'url':'https://example.org'}]:
            with self.subTest(body=bad), self.assertRaises(Invalid):
                self.g.dispatch('recommend', bad)
        self.assertFalse(self.fake.calls)
        for reply in [dict(code=-1), dict(code=200, data=dict(total=1, list=None))]:
            self.fake.reply = reply
            with self.assertRaises(Upstream):
                self.g.dispatch('recommend', dict(query_date='2026-12-27'))

    def test_success_reuse(self):
        status, original = self.create()
        self.assertEqual(status,200)
        self.assertEqual(original['data'],promotion()['data'])
        self.assertNotEqual(STORY['star_user_id'],self.fake.calls[0][1]['star_user_id'])
        self.g = Gateway(Ledger(self.root,'org'), self.fake)
        self.assertEqual(self.create(star_name='new')[1]['reqid'],original['reqid'])
        self.assertEqual(len(self.fake.calls),1)
        self.assertEqual(self.create(star_user_id='other')[0],200)
        self.assertEqual(len(self.fake.calls),2)
        self.assertEqual(self.ledger.ownership(),{})  # duplicated code does not grant ad visibility

    def test_registration(self):
        self.fake.reply = registration()
        self.assertEqual(self.g.dispatch('addplatformaccount',MEDIA)[0],200)
        self.assertTrue(self.g.dispatch('addplatformaccount',dict(MEDIA,platform_link='https://m.facebook.com/55555/'))[1]['reused'])
        self.assertEqual(self.g.dispatch('addplatformaccount',dict(MEDIA,star_user_id='new'))[0],409)
        self.assertEqual(len(self.fake.calls),1)

    def test_collision_with_existing_business(self):
        self.ledger.existing.update([account_key(3, MEDIA['platform_link']),digest('code','A012CD')])
        self.assertEqual(self.g.dispatch('addplatformaccount',MEDIA)[0],409)
        self.assertFalse(self.fake.calls)
        self.create()
        self.assertEqual(self.ledger.ownership(),{})

    def test_single_flight(self):
        seen, go = threading.Event(), threading.Event()
        def fn(*args):
            seen.set()
            go.wait(5)
            return promotion()
        self.fake.fn = fn
        with ThreadPoolExecutor(8) as pool:
            first = pool.submit(self.create)
            self.assertTrue(seen.wait(5))
            rest = [pool.submit(self.create) for _ in range(6)]
            results = [f.result() for f in rest]
            go.set()
            self.assertEqual([r[0] for r in results], [202]*6)
            self.assertEqual(first.result()[0],200)
        self.assertEqual(len(self.fake.calls),1)

    def test_unknown_and_operator(self):
        def fn(*args): raise TimeoutError
        self.fake.fn = fn
        _, x = self.create()
        self.assertEqual(x['state'],'unknown')
        self.g = Gateway(Ledger(self.root,'org'), self.fake)
        self.assertEqual(self.create()[0],409)
        self.assertEqual(len(self.fake.calls),1)
        with self.assertRaises(ValueError):
            self.ledger.reconcile(x['reqid'],'operator','case',{'code':200})
        self.ledger.reconcile(x['reqid'],'operator','receipt',promotion())
        self.assertEqual(self.create()[0],200)
        self.assertEqual(len(self.fake.calls),1)
        with self.assertRaises(ValueError):
            self.ledger.reconcile(x['reqid'],'operator','case')

    def test_bad_receipt(self):
        self.fake.reply['data']['deep_link'] = 'https://moboreels.com.invalid/a'
        self.assertEqual(self.create()[0],409)
        self.assertEqual(self.ledger.ownership(),{})
        rid = self.create()[1]['reqid']
        self.ledger.reconcile(rid,'operator','provider confirmed no creation')
        self.fake.reply = promotion()
        self.assertNotEqual(self.create()[1]['reqid'],rid)
        self.assertEqual(len(self.fake.calls),2)

    def test_recover_receipt_or_freeze(self):
        self.create()
        self.create(star_user_id='two')
        with self.ledger.db(True) as c:
            c.execute("UPDATE operations SET state='pending', result=NULL, code=NULL")
        self.ledger.receipt(self.fake.calls[1][2]).unlink()
        self.g = Gateway(Ledger(self.root,'org'), self.fake)
        self.assertEqual(self.create()[0],200)
        self.assertEqual(self.create(star_user_id='two')[0],409)
        self.assertEqual(len(self.fake.calls),2)

    def test_no_owner_no_data(self):
        for action, body in [('getorder',PERIOD),('getadlist',AD)]:
            self.assertEqual(self.g.dispatch(action,body)[1]['data'],dict(total=0,list=[]))
        self.assertFalse(self.fake.calls)

    def test_order_scope_before_pagination(self):
        self.create()
        star = self.fake.calls[0][1]['star_user_id']
        good = dict(code='A012CD', project_type='短剧', real_star_user_id=star, story_id=10123,
                    amount='20.20',institution_user_id='omit',star_user_id='omit',ref_order_id='ours')
        rows = [dict(good,code='OTHER',ref_order_id=str(i)) for i in range(99)]
        rows += [dict(good,real_star_user_id='other'), good,dict(good,ref_order_id='ours2')]
        def page(path,p):
            return dict(code=200,data=dict(total=102,list=rows[(p['page_index']-1)*100:p['page_index']*100]))
        self.fake.fn=page
        status, body = self.g.dispatch('getorder',dict(PERIOD,page_index=2,page_size=1))
        self.assertEqual(status,200)
        self.assertEqual(body['data']['total'],2)
        row = body['data']['list'][0]
        self.assertEqual(row['ref_order_id'],'ours2')
        self.assertEqual(row['real_star_user_id'],'post-1')
        self.assertNotIn('omit',str(row))
        self.assertEqual(self.g.dispatch('getorder',dict(PERIOD,code='OTHER'))[1]['data']['total'],0)
        self.assertEqual(self.g.dispatch('getorder',dict(PERIOD,story_id='2'))[1]['data']['total'],0)
        self.assertEqual(len(self.fake.calls),3)

    def test_ads_scope(self):
        self.create()
        ad = dict(code='A012CD',project_type=2,ad_time=AD['date'],amount='0.1250')
        self.fake.reply=dict(code=200,data=dict(total=2,list=[dict(ad,code='THEIRS'),ad]))
        self.assertEqual(self.g.dispatch('getadlist',AD)[1]['data'],dict(total=1,list=[ad]))
        self.ledger.existing.add(digest('code','A012CD'))
        self.assertEqual(self.g.dispatch('getadlist',AD)[1]['data']['total'],0)

    def test_incomplete_report(self):
        self.create()
        self.fake.reply=dict(code=200,data=dict(total=10,list=[]))
        with self.assertRaises(Upstream):
            self.g.dispatch('getadlist',AD)
        self.assertFalse(self.g.reports.cache)

    def test_http(self):
        token = uuid.uuid4().hex
        with Server(('127.0.0.1',0),Handler) as srv:
            srv.auth=('Bearer '+token).encode()
            srv.gateway=self.g
            self.fake.reply=dict(code=200,data=dict(total=0,list=[]))
            t=threading.Thread(target=srv.serve_forever,daemon=True)
            t.start()
            try:
                s=requests.Session()
                s.trust_env=False
                url='http://127.0.0.1:%s%s'%(srv.server_port,PREFIX)
                self.assertEqual(s.post(url+'getlist',json={}).status_code,401)
                self.assertEqual(s.post(url+'recommend',json={}).status_code,401)
                s.headers.update(Authorization='Bearer '+token)
                for name,expected in [('getlist',200),('recommend',200),('getlist?a=1',404),('other',404),('getcodeinfo',400)]:
                    self.assertEqual(s.post(url+name,json={}).status_code,expected)
                self.assertEqual(s.post(url+'getlist',data='{}').status_code,415)
                self.assertEqual(len(self.fake.calls),2)
            finally:
                srv.shutdown()
                t.join(3)


if __name__ == '__main__':
    unittest.main(verbosity=2)
