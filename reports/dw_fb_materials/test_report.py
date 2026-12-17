"""Regression tests with an isolated session DB and synthetic paid ads."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import gzip
import hashlib
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import threading
import time
import unittest
from unittest.mock import Mock, patch

from access import authorize
from catalog import catalog, compact
from facts import aggregate, revenue_rows
from live import LiveGroup
from publish import SCHEMA, SUMS
from query import report


def sessions(path):
    with closing(sqlite3.connect(path)) as cn:
        cn.executescript("""
          CREATE TABLE drama_admin_session(session_token,tenant_key,source,user_id,expires_at);
          CREATE TABLE drama_admin_user(user_id,tenant_key,status,email);
          INSERT INTO drama_admin_user VALUES(1,'org','active','Member@example.test'),
              (2,'org','active','nonmember@example.test'),(3,'org','disabled','member@example.test');
        """)
        tomorrow = int(time.time())+86400
        cn.executemany('INSERT INTO drama_admin_session VALUES(?,?,?,?,?)',[
            ('member','org','feishu_web',1,tomorrow),('other','org','feishu_internal',2,tomorrow),
            ('disabled','org','feishu_web',3,tomorrow),('expired','org','feishu_web',1,1),
            ('foreign','different','feishu_web',1,tomorrow),('local','org','admin',1,tomorrow)])
        cn.commit()
    return {hashlib.sha256(b'member@example.test').hexdigest()}


def snapshot(root):
    dates = ['2026-12-01','2026-12-02','2026-12-03']
    with closing(sqlite3.connect(root/'report.sqlite')) as cn, closing(catalog(root/'catalog.db')) as db:
        cn.executescript(SCHEMA)
        for i in range(1,44):
            series = '31025' if i==1 else '32062'
            cid = 'CID'+str(i)
            name = 'BJ-'+series+'-EN-混剪-第'+str(i)+'版.mp4'
            ad = '12025522096852'+str(i).zfill(4)
            vid = str(55500031025001+i)
            ref = [ad,str(6666663102500+i),vid,'7989100000','100_'+vid,'https://fb.me/Example',1,'/100/videos/'+vid+'/',0]
            cn.execute('INSERT INTO material VALUES(?,?,?,?,?,?,?,?,?,?)',
                      (i,cid,name,series,'Story '+cid,'en',1,0,0,compact(ref).decode()))
            db.execute('INSERT INTO ads VALUES(?,?,?,?,?)',(int(ad),1,i,i,12))
            cn.execute('INSERT INTO lookup VALUES(?,?,?,?)',('video',vid,i,''))
            cn.execute('INSERT INTO lookup VALUES(?,?,?,?)',('post',vid,i,''))
            for j,day in enumerate(dates,1):
                cn.execute('INSERT INTO daily VALUES(?,?,?,?,?,?,?,?,?,?)',
                          (day,i,i*j*100,10,40,i,1,1,1,1))
                cn.execute('INSERT INTO members VALUES(?,?,?)',(i,day,' '+ad+' '))
        daily = {day:cn.execute('SELECT count(*),'+SUMS+' FROM daily WHERE day=?',(day,)).fetchone() for day in dates}
        info = dict(days=dates,generated='2026-12-03 12:17:01',languages=['en'],totals=daily,asof=dict.fromkeys(dates,'2026-12-03 12:05:00'))
        cn.execute('INSERT INTO info VALUES(?)',(json.dumps(info),))
        cn.commit()
        db.commit()


class TestAccess(unittest.TestCase):
    def setUp(self):
        t = TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.path = Path(t.name)/'auth.db'
        self.members = sessions(self.path)

    def call(self, token, membership=None):
        return authorize('sid='+token,self.path,cookie_name='sid',tenants=lambda:{'org'},
                         membership=membership or (lambda:self.members))

    def test_bound_identity_only(self):
        for token,code in (('member',200),('other',403),('disabled',403),('expired',401),
                           ('foreign',403),('local',403),('missing',401),('',401)):
            self.assertEqual(self.call(token),code,token)
        self.members.clear()
        self.assertEqual(self.call('member'),403)

    def test_errors_and_duplicates(self):
        def unavailable():
            raise TimeoutError()
        self.assertEqual(self.call('member',unavailable),503)
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("UPDATE drama_admin_user SET status='active' WHERE user_id=3")
            db.commit()
        self.assertEqual(self.call('member'),403)

    def test_revocation_during_request(self):
        def revoke():
            with closing(sqlite3.connect(self.path)) as db:
                db.execute("DELETE FROM drama_admin_session WHERE session_token='member'")
                db.commit()
            return self.members
        self.assertEqual(self.call('member',revoke),403)

    def test_membership_outlives_request_but_never_caches_access(self):
        group = LiveGroup()
        self.addCleanup(group.close)
        proc = Mock()
        proc.poll.return_value = None

        def spawn(*args, **kwargs):
            proc.owner = threading.current_thread()
            return proc

        def read(*args):
            # The Linux SQL gate exits when the thread that launched it exits.
            if not proc.owner.is_alive():
                return b''
            return ('1\n'+''.join(x+'\n' for x in self.members)+'90987021\n').encode()

        def request():
            with ThreadPoolExecutor(max_workers=1) as handler:
                return handler.submit(self.call,'member',group).result(timeout=5)

        with patch('live.cli',return_value=(['mysql'],{})), \
                patch('live.subprocess.Popen',side_effect=spawn) as launch, \
                patch('live.select') as select, patch('live.os') as os:
            select.select.return_value = ([proc.stdout],[],[])
            os.read.side_effect = read
            self.assertEqual(request(),200)
            self.assertEqual(request(),200)
            self.members.clear()
            self.assertEqual(request(),403)
            self.assertEqual(launch.call_count,1)
            self.assertEqual(proc.stdin.write.call_count,3)

    def test_disconnected_gate_reopens_once_and_still_fails_closed(self):
        group = LiveGroup()
        self.addCleanup(group.close)
        member = ('1\n'+next(iter(self.members))+'\n90987021\n').encode()
        with patch('live.cli',side_effect=lambda **kw: (['mysql'],{})), \
                patch('live.subprocess.Popen',side_effect=lambda *a,**kw: Mock(poll=lambda:None)) as launch, \
                patch('live.select') as select, patch('live.os') as os, \
                self.assertLogs('dw-fb',level='WARNING'):
            select.select.return_value = ([1],[],[])
            os.read.side_effect = [b'',member, b'',b'1\n90987021\n', b'',b'', b'0\n90987021\n']
            self.assertEqual(self.call('member',group),200)
            self.assertEqual(self.call('member',group),403)
            self.assertEqual(self.call('member',group),503)
            self.assertEqual(launch.call_count,4)
            self.assertEqual(self.call('member',group),503)
            self.assertEqual(os.read.call_count,7)


class TestMetrics(unittest.TestCase):
    def setUp(self):
        t = TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = Path(t.name)
        snapshot(self.root)

    def test_field_isolation(self):
        for name,value,n in [('series','31025',1),('series','3102',0),('title','31025',0),
                             ('video','31025',0),('ad','120255220968520001',1),('video','55500031025002',1)]:
            self.assertEqual(report({name:value},self.root)['n'],n,name)
        self.assertEqual(report(dict(series='31025',name='32062'),self.root)['n'],0)
        self.assertEqual(report(dict(series='31025',cid='CID1'),self.root)['n'],1)
        self.assertEqual(report(dict(post='100_55500031025002'),self.root)['n'],1)
        self.assertEqual(report(dict(post='200_55500031025002'),self.root)['n'],0)
        self.assertEqual(report(dict(series='32062',page=2),self.root)['items'][0]['mid'],3)

    def test_period(self):
        p = dict(series='31025',start='2026-12-01',end='2026-12-03')
        data = report(p,self.root)
        rows = report(dict(p,view='day'),self.root)
        self.assertEqual(data['n'],1)
        self.assertEqual(rows['n'],3)
        self.assertEqual(rows['totals'],data['totals'])
        self.assertEqual(data['totals'],[600,30,120,3,3,3,3])
        self.assertEqual(data['totals'],report(dict(series='31025',preset='month'),self.root)['totals'])
        self.assertEqual(data['totals'],[sum(c) for c in list(zip(*data['trend']))[2:]])
        with self.assertRaises(ValueError):
            report(dict(p,start='2026-11-30'),self.root)

    def test_revenue_join(self):
        f = self.root/'test.gz'
        f.write_bytes(gzip.compress(b'101 202 11 22 3 4\n101 202 5 6 1 0\n101 203 900 500 9 9\n'))
        data = aggregate([(101,12,202,88,22,100),(102,12,202,88,22,80)],revenue_rows(f))
        self.assertEqual(data[88][:7],[180,16,28,4,4,2,1])


if __name__=='__main__':
    unittest.main()
