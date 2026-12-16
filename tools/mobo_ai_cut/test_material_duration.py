import os
import sqlite3
import unittest
from unittest.mock import patch

import material_duration as m
from duration_db import serve, SCHEMA
from edit_duration import resolve


class StoreTest(unittest.TestCase):
    def setUp(self):
        self.db=sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.db.executescript(SCHEMA)
        self.user='root'
        self.clock=100
        self.url='https://ads-ai.example/m.mp4?signature=private'
        self.proof=dict(sha='a'*64,receipt='1234')
        w=patch.object(m,'request',side_effect=lambda x:serve(self.db,self.user,x,self.clock))
        w.start()
        self.addCleanup(w.stop)
        m._MISS.clear()

    def test_precedence_and_scope(self):
        self.assertTrue(m.remember(1,self.url,632.18,**self.proof))
        self.assertTrue(m.remember(1,self.url,632.18,**self.proof))
        for value in (0,'0',None,'',0.0):
            self.assertEqual(m.effective('1',self.url,value,**self.proof),632.18)
        self.assertEqual(m.effective(1,self.url,632),632)
        for value in (-1,'bad','NaN','inf'):
            self.assertIsNone(m.effective(1,self.url,value))
        self.assertIsNone(m.effective('2',self.url,None))
        self.assertIsNone(m.effective(1,self.url+'new',0))
        self.assertIsNone(m.lookup(1,self.url,sha='a'*64,receipt='543'))
        self.assertFalse(m.remember(1,self.url,633,sha='b'*64,receipt='543'))
        self.assertNotIn('private',str(self.db.execute('select * from material_duration').fetchall()))

    def test_shared_and_expiry(self):
        self.user='fb-auto-post'
        self.assertEqual(m.probe_once('1',self.url,lambda _:645.1),645.1)
        self.user='x-post-daily'
        self.assertEqual(m.probe_once('1',self.url,lambda _:self.fail()),645.1)
        self.clock+=8*86400
        self.assertIsNone(m.lookup(1,self.url))
        with self.assertRaises(PermissionError):
            m.remember(1,self.url,7,**self.proof)
        self.user='root'
        self.assertTrue(m.remember(1,self.url,632,**self.proof))
        self.user='x-post-daily'
        self.assertFalse(m.remember(1,self.url,601))
        self.assertEqual(m.lookup(1,self.url),632)
        self.user='unrelated'
        with self.assertRaises(PermissionError):
            m.lookup(1,self.url)

    def test_zero_never_saved(self):
        for value in (0,'Nan',float('inf'),None,-4,True):
            self.assertFalse(m.remember(2,self.url,value,**self.proof))
        self.assertIsNone(m.lookup(2,self.url))
        with patch.object(m,'request',return_value={}):
            self.assertEqual(m.effective(1,self.url,631),631)
            self.assertIsNone(m.effective(1,self.url,0))

    def test_rows_and_url(self):
        self.assertTrue(m.remember(1,self.url,632.18,**self.proof))
        a=dict(material_id='1',media_url=self.url,video_duration=None)
        rows=[a,dict(a,material_id=4),dict(a,media_url=self.url+'?'),dict(a,video_duration=3)]
        result=m.cached_rows(iter(rows))
        self.assertEqual([v['video_duration'] for v in result],[632.18,None,None,3])
        self.assertIsNone(rows[0]['video_duration'])

    def test_edit_mismatch(self):
        s=dict(material='1',req=dict(url=self.url),mark={'safe':True},qa=dict(duration=632.18))
        self.assertEqual(resolve(s,632),(632.,'catalog'))
        with self.assertRaisesRegex(ValueError,'duration mismatch'):
            resolve(s,77)
        with patch('edit_duration.proof',return_value=self.proof):
            self.assertTrue(m.remember(1,self.url,632.18,**self.proof))
            self.assertEqual(resolve(s,0),(632.18,'edit_qa'))
            s['qa']['duration']=630
            with self.assertRaisesRegex(ValueError,'duration mismatch'):
                resolve(s,0)


@unittest.skipUnless(os.name=="posix","Linux on-host socket")
class PrivateUnixTest(unittest.TestCase):
    def test_round_trip(self):
        from duration_db import Handler
        import socketserver,threading,tempfile
        with tempfile.TemporaryDirectory() as d, patch.object(m,'SOCKET',d+'/cache.sock'):
            db=sqlite3.connect(':memory:',check_same_thread=False)
            self.addCleanup(db.close)
            db.executescript(SCHEMA)
            with socketserver.UnixStreamServer(m.SOCKET, Handler) as sock:
                sock.db=db
                t=threading.Thread(target=sock.serve_forever,daemon=True)
                t.start()
                try:
                    with patch('pwd.getpwuid') as user:
                        user.return_value.pw_name='root'
                        url='https://test.invalid/a.mp4'
                        self.assertTrue(m.remember(1,url,656.78,sha='f'*64,receipt='15'))
                        self.assertEqual(m.lookup(1,url),656.78)
                        user.return_value.pw_name='fb-auto-post'
                        self.assertEqual(m.lookup(1,url),656.78)
                        self.assertFalse(m.remember(2,url,2,sha='f'*64,receipt='15'))
                        self.assertTrue(m.remember(2,url,900))
                        user.return_value.pw_name='other'
                        self.assertIsNone(m.lookup(1,url))
                finally:
                    sock.shutdown()
                    t.join()
