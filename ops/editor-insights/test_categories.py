"""Exercise the incremental cursor and rebuild using only a temporary catalogue."""
import io
import os
import re
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
import zipfile

space=tempfile.TemporaryDirectory()
os.environ['EDITOR_INSIGHTS_ROOT']=space.name
import catalog
import excel
import fixture
import report
import snapshot
from source import connect,parquet


class CategoryTests(unittest.TestCase):
    def test_hourly_corrections(self):
        original=fixture.fixtures()
        meta=dict(earliest='2026-11-01',started='1970-01-01 09:16:40')
        self.assertEqual(snapshot.category_since(meta),4600)
        folder=catalog.CAT/'material'
        f=dict(filters={'from':'2026-12-01','to':'2026-12-31'})
        initial=report.query(f)
        old=dict(f,version=original['version'],revision=initial['revision'])
        self.assertEqual(initial['rows'][0]['details']['精剪']['spent'],1000)

        # Emulate only MySQL literal/function spelling; run the real page predicates.
        src=sqlite3.connect(':memory:')
        src.create_function('FROM_UNIXTIME',1,lambda x:x)
        src.create_function('UNIX_TIMESTAMP',1,lambda x:x)
        src.create_function('HEX',1,lambda x:None if x is None else x.encode().hex().upper())
        src.execute('create table ads_custom_source(id int,product text,updated_at int,category text,data_source int)')
        src.executemany('insert into ads_custom_source values(?,?,?,?,?)',[
            (1,"O'Neil",1000,'create second',6),(2,'A',4601,None,6),
            (3,'',4601,'',6),(4,'A',4601,'create second',6),(5,'A',4601,'image',6),
            (6,None,8199,'fine cut',6),(7,'A',999,'mixed',6),(8,'A',8200,'commentary',6),
            (9,'B',4900,'slice',6),(10,'A',4800,'image',1)])
        pages=[]
        def mysql(sql,**kw):
            sql=sql.replace(' FORCE INDEX(pu)','')
            sql=re.sub(r"_utf8mb4 (X'[0-9A-F]*')",r'CAST(\1 AS TEXT)',sql)
            rows=src.execute(sql).fetchall()
            if 'LIMIT' in sql:
                pages.append([r[0] for r in rows])
            return ''.join('\t'.join('NULL' if v is None else str(v) for v in row)+'\n' for row in rows).encode()

        with connect() as db,patch.object(catalog,'mysql',mysql):
            for lo,hi in [(0,4),(4,8)]:
                parquet(db,f"from '{folder.as_posix()}/one.parquet' where mid>{lo} and mid<={hi}",
                        folder/f'{lo:012}-{hi:012}.parquet')
            (folder/'one.parquet').unlink()
            stats=catalog.sync_categories(db,folder,4600,8200,8,self.fail,2)
            self.assertEqual(pages,[[1,2],[3,4],[5,6],[]])
            self.assertEqual((stats['scanned'],stats['patched'],stats['late']),(6,4,0))
            actual=dict(db.execute(f"select mid,cat from '{folder.as_posix()}/*.parquet'").fetchall())
            self.assertEqual(actual,{1:'create second',2:None,3:'',4:'create second',5:'image',
                                     6:'fine cut',7:'fine cut',8:'cut mixed'})
            with patch.object(snapshot,'build',side_effect=RuntimeError('injected interruption')):
                with self.assertRaisesRegex(RuntimeError,'injected'):
                    snapshot.publish(db,meta,stats)
            self.assertEqual(snapshot.category_since(meta),4600)
            self.assertEqual(report.query(f)['version'],initial['version'])
            replay=catalog.sync_categories(db,folder,4600,8200,8,self.fail,2)
            self.assertEqual(replay['patched'],0)
            snapshot.publish(db,meta,replay)
            self.assertEqual(snapshot.category_since(meta),8200)
            now=report.query(f)
            self.assertNotEqual(initial['version'],now['version'])
            self.assertFalse(now['cached'])
            self.assertEqual(initial['total'],now['total'])
            self.assertEqual(report.query(old)['rows'],initial['rows'])
            # Include C, which holds the unattributed paid row in the fixture.
            self.assertEqual(report.query(dict(filters=dict(f['filters'],apps=['A','B','C'])))['rows'],now['rows'])
            detail=next(r for r in now['rows'] if r['id']==1)['details']['二创']
            self.assertEqual((detail['produced'],detail['paid'],detail['spent'],detail['income'],
                              detail['running'],detail['hot'],detail['violations']),(2,2,1800,290,1,1,3))
            self.assertEqual(next(r for r in now['rows'] if r['id']==2)['details']['精剪']['spent'],550)
            with zipfile.ZipFile(io.BytesIO(excel.render(now,f))) as z:
                self.assertIn(b'<v>1800</v>',z.read('xl/worksheets/sheet2.xml'))
            # A late commit within the overlap and an edit exactly at the last boundary.
            src.execute("update ads_custom_source set category='slice',updated_at=8198 where id=2")
            second=catalog.sync_categories(db,folder,8200,11800,8,self.fail,3)
            self.assertEqual(second['patched'],2)
            self.assertEqual(db.execute(f"select cat from '{folder.as_posix()}/*.parquet' where mid in (2,8) order by mid").fetchall(),
                             [('slice',),('commentary',)])
            # Simulate an insert committed below a previously seen PK boundary.
            last=folder/'000000000004-000000000008.parquet'
            db.execute(f"create temp table backup as from '{last.as_posix()}'")
            parquet(db,'from backup where mid<>8',last)
            def restore(lo,hi):
                self.assertEqual((lo,hi),(4,8))
                parquet(db,'from backup',last)
            repair=catalog.sync_categories(db,folder,11800,12000,8,restore,2)
            self.assertEqual((repair['patched'],repair['late']),(1,1))
            self.assertEqual(db.execute(f"select count(*) from '{folder.as_posix()}/*.parquet'").fetchone()[0],8)
            with self.assertRaisesRegex(RuntimeError,'clock'):
                catalog.sync_categories(db,folder,11800,11799,8,self.fail)
        src.close()


if __name__=='__main__':
    unittest.main()
