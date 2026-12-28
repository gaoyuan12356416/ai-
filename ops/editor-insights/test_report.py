"""Run with python -B ops/editor-insights/test_report.py in an isolated temporary root."""
import http.client
import io
import json
import os
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path
import xml.etree.ElementTree as ET

space=tempfile.TemporaryDirectory()
os.environ['EDITOR_INSIGHTS_ROOT']=space.name
import fixture
import report
import server
import teams
import excel
from source import connect,atomic_json


def get(**more):
    return report.query(dict(filters={'from':'2026-12-01','to':'2026-12-31',**more}))


class ReportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.meta=fixture.fixtures()

    def test_compare(self):
        totals=get()['total']
        self.assertEqual([totals[k] for k in report.METRICS if k!='roas'],[7,5,3,1,13370.01,1004,3])
        self.assertAlmostEqual(totals['roas'],1004/13370.01)
        fb=get(platforms=['0'],apps=['A'],editors=[1],teams=['甲'])['total']
        self.assertEqual((fb['produced'],fb['paid'],fb['running'],fb['hot'],fb['violations']),(5,3,3,1,3))
        tt=get(platforms=['3'])['total']
        self.assertEqual((tt['paid'],tt['spent'],tt['hot'],tt['violations']),(1,800,1,None))
        cohort=get(madeFrom='2026-11-01',madeTo='2026-11-30')['total']
        self.assertEqual((cohort['produced'],cohort['paid'],cohort['spent']),(1,1,550))
        self.assertEqual(get(teams=['未分组'])['total']['produced'],2)
        self.assertEqual(get(group='team')['total'],totals)
        self.assertEqual(get(group='initiator',owner=[2],op=[1],events=['VO'],adtypes=[0],
                             optimizers=[5],tag='high_quality',series=['41'],content=['c1'])['total']['running'],1)

    def test_boundaries_and_keywords(self):
        r=get(editors=[1])['rows'][0]
        self.assertEqual(list(r['details']),report.CATS)
        parts=list(r['details'].values())
        self.assertEqual([x['running'] for x in parts],[0,1,1,1,0,0])
        self.assertEqual([x['hot'] for x in parts],[0,0,0,1,0,0])
        for k in report.METRICS:
            if k!='roas':
                self.assertAlmostEqual(sum(x[k] for x in parts),r[k])
        w=get(words=['迭代','跑量迭代'])
        self.assertEqual({a['word']:a['produced'] for a in w['rows']},{'迭代':2,'跑量迭代':2})
        self.assertEqual(get(words=["x' OR 1=1 --"])['rows'],[])
        self.assertTrue(get(editors=[1])['cached'])

    def test_comparison_and_fast_path(self):
        fast=get(editors=[1],compare='1')
        self.assertEqual(fast['total']['quality'],2)
        self.assertEqual(fast['total']['running'],3)
        full=get(editors=[1],compare='1',apps=['A','B'])
        self.assertEqual(fast['total'],full['total'])
        self.assertEqual(fast['rows'],full['rows'])
        export=excel.render(fast,{'types':['混剪','精剪']})
        with zipfile.ZipFile(io.BytesIO(export)) as book:
            self.assertIn('当期超千素材数',book.read('xl/worksheets/sheet2.xml').decode())
        with self.assertRaises(ValueError):
            get(dataType='2')

    def test_permissions(self):
        from server import Server,Handler
        api=Server(('127.0.0.1',0),Handler)
        def auth(cookie):
            if not cookie:
                raise server.Access(401,'login')
            return dict(user_id='a',is_admin=cookie=='admin',permissions={'editor_insights':cookie=='reader'})
        api.auth=auth
        thread=threading.Thread(target=api.serve_forever,daemon=True)
        thread.start()
        try:
            for key in ['query','export','options','membership']:
                for cookie in ('','none','reader','admin'):
                    method='GET' if key in ['options','membership'] else 'POST'
                    conn=http.client.HTTPConnection(*api.server_address)
                    body=dict(filters={'from':'2026-12-01','to':'2026-12-31'},version=self.meta['version'],revision=teams.revision())
                    conn.request(method,server.PREFIX+key,json.dumps(body),headers={'Cookie':cookie,
                        'Content-Type':'application/json','Origin':'https://ai.yingliangads.com'})
                    res=conn.getresponse()
                    self.assertEqual(res.status,401 if not cookie else 403 if cookie=='none' or
                                     (cookie=='reader' and key=='membership') else 200)
                    res.read()
                    conn.close()
            for admin in [False,True]:
                conn=http.client.HTTPConnection(*api.server_address)
                conn.request('POST',server.PREFIX+'membership','{}',headers={'Cookie':'admin' if admin else 'reader',
                            'Origin':'https://example.org','Content-Type':'application/json'})
                self.assertEqual(conn.getresponse().status,403)
                conn.close()
        finally:
            api.shutdown()
            api.server_close()

    def test_workbook(self):
        r=get()
        body=dict(filters=r['filters'],revision=r['revision'],version=r['version'])
        pointer=report.DATA/'current.json'
        atomic_json(pointer,dict(version='20261228110000'))
        try:
            same=report.query(body)
            self.assertEqual(same['total'],r['total'])
            book=excel.render(same,body)
        finally:
            atomic_json(pointer,dict(version=r['version']))
        with zipfile.ZipFile(io.BytesIO(book)) as z:
            self.assertIsNone(z.testzip())
            for i,count in [(1,len(r['rows'])+5),(2,len(r['rows'])*6+4)]:
                sheet=ET.fromstring(z.read('xl/worksheets/sheet%d.xml'%i))
                self.assertEqual(len(sheet.findall('.//{*}row')),count)

    def test_z_transfer(self):
        before=teams.revision()
        self.assertEqual(get(**{'from':'2027-01-01','to':'2027-01-31'})['rows'][0]['team'],'乙')
        teams.correct(1,'乙','2026-12-03','admin',before,before)
        teams.sync([['小林','乙'],['小黄','丙']],[(1,'小林'),(2,'小黄')],'2027-01-02')
        self.assertEqual(teams.revision(),before+1)
        after=get(**{'to':'2027-01-31','editors':[1]})
        self.assertEqual({r['team']:r['hot'] for r in after['rows']},{'甲':1,'乙':0})
        self.assertEqual(after['total']['paid'],4)
        self.assertEqual(sum(r['paid'] for r in after['rows']),5)
        prior=report.query(dict(filters=after['filters'],revision=before))
        self.assertEqual(next(r for r in prior['rows'] if r['team']=='乙')['spent'],9200.01)
        with self.assertRaises(ValueError):
            teams.sync([],[(1,'小林')])
        self.assertEqual(teams.revision(),before+1)


if __name__=='__main__':
    unittest.main()
