"""Delivery authentication, cache-hit capture, replay and origin dedup tests."""
import hashlib
import json
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from features.tt_landing import edgeone as e
from features.tt_landing.collect import database, ingest, project


def row(rid='12345678901', path='/tt', **extra):
    return dict(RequestID=rid, RequestHost=e.HOST, RequestUrl=path,
                RequestUrlQueryString='af_adset_id=profile', RequestMethod='GET',
                RequestTime='2026-12-03T11:00:00Z', ClientIP='198.51.100.9',
                RequestUA='Mobile Safari', RequestReferer='https://tiktok.com/',
                EdgeResponseStatusCode=200, EdgeResponseBodyBytes=1200,
                EdgeResponseBytes=1450, **extra)


class EdgeTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.spool=self.root/'edge.sqlite3'
        self.db_path=self.root/'events.sqlite3'
        self.key=b'k'*32

    def test_delivery_json_array_and_json_lines(self):
        rows=[row(),row('22345678901','/tt-code')]
        self.assertEqual(e.decode_batch(json.dumps(rows).encode()),rows)
        self.assertEqual(e.decode_batch(('\n'.join(json.dumps(r)for r in rows)+'\n').encode()),rows)
        with self.assertRaises(json.JSONDecodeError):
            e.decode_batch(b'{broken}\n')

    def test_authentication(self):
        cfg=dict(access_id='testid',access_key='k'*32)
        stamp=1796295600
        md5=hashlib.md5((e.INGEST_PATH+'-%s-10-' % stamp+cfg['access_key']).encode()).hexdigest()
        url=e.INGEST_PATH+'?access_key=testid&auth_key=%s-10-%s' % (stamp,md5)
        self.assertTrue(e.authorize(urlsplit(url),cfg,stamp))
        self.assertFalse(e.authorize(urlsplit(url),cfg,stamp+301))
        self.assertFalse(e.authorize(urlsplit(url.replace('testid','bad')),cfg,stamp))
        self.assertFalse(e.authorize(urlsplit(url+'&auth_key=another'),cfg,stamp))
        self.assertFalse(e.authorize(urlsplit(url.replace(e.INGEST_PATH,e.PROBE_PATH)),cfg,stamp))

    def test_origin_first_and_hit_and_replay(self):
        one=row()
        line=e.normalize(one)[-1]
        log=self.root/'access.log'
        log.write_bytes(line)
        with closing(database(self.db_path)) as db, patch('features.tt_landing.collect.country',return_value='US'):
            ingest(db,log,self.key,{})
            self.assertEqual(db.execute('SELECT COUNT(*) FROM event').fetchone()[0],1)
            expected=db.execute('SELECT visitor FROM event').fetchone()[0]
            stats=e.store_rows([one,row('22345678901','/tt-code')],self.spool)
            self.assertEqual(stats['added'],2)
            e.import_pages(db,self.key,{},self.spool)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM event').fetchone()[0],2)
            self.assertEqual(set(r[0]for r in db.execute('SELECT visitor FROM event')),{expected})
            self.assertEqual(e.store_rows([one],self.spool)['added'],0)
            self.assertEqual(e.import_pages(db,self.key,{},self.spool),0)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM event').fetchone()[0],2)

    def test_edge_first_then_origin(self):
        one=row()
        e.store_rows(one,self.spool)
        with closing(database(self.db_path)) as db, patch('features.tt_landing.collect.country',return_value='US'):
            e.import_pages(db,self.key,{},self.spool)
            log=self.root/'access.log'
            log.write_bytes(e.normalize(one)[-1])
            ingest(db,log,self.key,{})
            self.assertEqual(db.execute('SELECT COUNT(*) FROM event').fetchone()[0],1)
            self.assertEqual(db.execute('SELECT entry_account,referrer FROM event').fetchone(),('profile','TikTok'))

    def test_scoped_retention_and_unknown_bytes(self):
        bad=row();bad['RequestID']=''
        unknown=row('32345678901');unknown.pop('EdgeResponseBodyBytes')
        other=row('42345678901','/api/admin/jobs')
        resolve=row('52345678901','/api/public/tt-code/resolve')
        stats=e.store_rows([bad,unknown,other,resolve],self.spool)
        self.assertEqual((stats['invalid'],stats['retained']), (1,2))
        with closing(e.connect(self.spool)) as db:
            self.assertIsNone(db.execute('SELECT body_bytes FROM edge_request WHERE id=?',('32345678901',)).fetchone()[0])
            self.assertIsNone(db.execute('SELECT page_line FROM edge_request WHERE id=?',('52345678901',)).fetchone()[0])

    def test_origin_without_trusted_marker_is_not_deduplicated(self):
        line=e.normalize(row())[-1]
        self.assertEqual(e.identity(line,'origin',77),('eo:12345678901',0))
        self.assertEqual(e.identity(line.replace(b'eo=12345678901',b'eo=-'),'origin',77),('origin',77))
        self.assertEqual(e.identity(line.replace(b'GET /tt?',b'GET /api/public/tt-code/resolve?'),'origin',77),('origin',77))


if __name__=='__main__':
    unittest.main()
