import json
from pathlib import Path
import sqlite3
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'features'))
from ai_video_editing import catalog_imports
from ai_video_editing.catalog import Catalog, decode_key
from ai_video_editing.runtime import Runtime, Fault
from ai_video_editing.youtube_material_io import resolve_drama
from clip_batches import netshort
from clip_batches.sources import Sources
from clip_batches.store import normalize

CID = '1808055875428081665'
CFG = dict(name='麦芽', catalog='netshort', product_id=3731, languages=['en'], mode='independent',
           min_seconds=60, max_seconds=150, style='hook', free_only=True, distribution='each',
           enabled=True, intake='auto')


class TestNetShort(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        db = self.root / 'db'
        conn = sqlite3.connect(db)
        conn.execute('create table catalog(story_id text primary key, status int, data text)')
        for offset, locale in enumerate(('en_US','fr_FR','it_IT')):
            cid = str(int(CID)+offset)
            item = dict(shortPlayId=cid, language=locale, shortPlayLibraryRemark='N003',
                        free_chapter_count=2, shortPlayName='Test', status=1)
            conn.execute("insert into catalog values(?,?,?)", (cid, int(offset!=2), json.dumps(item)))
        conn.commit()
        conn.close()
        self.ns = netshort.Library(db, Mock())
        self.ns.provider.episodes.return_value = [dict(order=n, url='https://example.org/%s'%n) for n in (1,2,3)]
        mock = patch('clip_batches.netshort.library', return_value=self.ns)
        mock.start()
        self.addCleanup(mock.stop)
        self.src = Sources(Catalog(SimpleNamespace(DB_NAME='test')))
        self.entry = self.src.preview(CFG, 'resource', [dict(id='N003',count=1)])[0]

    def test_lookup(self):
        self.assertEqual(self.entry['content_id'], CID)
        self.assertEqual(self.entry['episodes'], [1,2])
        self.assertEqual(len(self.ns.lookup('resource',['N003'])['N003']),2)
        key = self.entry['source_key']
        self.assertEqual(decode_key(key, 'netshort'),[CID,'en_US','N003'])
        self.assertEqual([r['number'] for r in self.src.cat.episodes('netshort',key,private=True)['items']], [1,2])
        self.assertEqual(self.src.verify_range(CFG, dict(self.entry,key=key,episodes=[1])), [1])
        d=resolve_drama(self.src.cat,'netshort',key)
        self.assertEqual((d['content_id'], d['country'], d['language'], d['product_id']), (CID,'US','en',3731))
        with self.assertRaises(Fault):
            self.ns.exact([CID,'fr_FR','N003'])

    def test_pair_and_rights(self):
        self.assertEqual(normalize(CFG)['intake'],'auto')
        for update in [dict(free_only=False),dict(catalog='moboreels'),dict(product_id=3642),dict(style='dw_recut')]:
            with self.assertRaises(Fault):
                normalize(dict(CFG,**update))
        self.src.db.query = Mock(return_value=[dict(id=3731,name=netshort.NAME)])
        self.src.db.initiator = Mock(return_value=1)
        self.src.cat.platform.mysql_csv_contains_expr=lambda *a: 'yes'
        with self.assertRaises(Fault):
            self.src.product(dict(admin=False,email='x'),3731)
        self.assertEqual(self.src.product(dict(admin=False,email='x',netshort_library=True),3731)['id'], 3731)

    def test_receipt_binding(self):
        from ai_video_editing.youtube_material_io import MaterialIO
        platform=SimpleNamespace(DB_NAME='test', COS_BUCKET='test-123',COS_REGION='ap-hongkong')
        io=MaterialIO.__new__(MaterialIO)
        io.db=Mock()
        io.bucket,io.region=platform.COS_BUCKET,platform.COS_REGION
        io.db.initiator.return_value=248
        key=self.entry['source_key']
        drama=self.ns.material(decode_key(key,'netshort'),key)
        task=dict(task_id='at_'+'c'*32, version=1,sha256='a'*64)
        request=io.request(task,drama,{})
        item=dict(task,drama=drama,request=request,receipt_id='123')
        row=dict(request,product=netshort.NAME,data_source_id='',type=2,is_delete=0,id=777)
        io.db.formal.return_value=[row]
        io.db.receipt.return_value=[dict(id='123',source_id=777,source_type=3)]
        self.assertEqual(io.formal(item),('777','123',''))
        for changes in [dict(data_source_id='wrong'),dict(language='fr'),dict(initiator=999),
                        dict(product='社媒moboreel'),dict(url='different'),dict(is_delete=1)]:
            io.db.formal.return_value=[dict(row,**changes)]
            self.assertFalse(io.formal(item)[0])
        io.db.formal.return_value=[row]
        self.assertFalse(io.formal(dict(item,sha256='f'*64))[0])
        self.assertFalse(io.formal(dict(item,request=dict(request,content_id='bad')))[0])
        self.assertFalse(io.formal(dict(item,receipt_id='555'))[0])
        self.assertFalse(io.formal(dict(item,request=dict(request,app_id=3642)))[0])

    def test_worker_lease(self):
        rt=Runtime(self.root/'rt')
        actor=dict(tenant_key='clip-batches:T',user_id='1')
        catalog_imports.setup(rt)
        row=catalog_imports.submit(rt, actor, dict(product='netshort',key=self.entry['source_key'],episodes=[1]))['items'][0]
        self.assertIsNone(catalog_imports.claim(rt))
        j=catalog_imports.claim(rt,batches=True)
        self.assertEqual(j['id'],row['id'])
        catalog_imports.progress(rt,j,1,10,'name')
        self.assertIsNone(catalog_imports.claim(rt,batches=True))
        with rt.db(True) as db:
            db.execute("update catalog_imports set expires=0")
        self.assertIsNone(catalog_imports.claim(rt))
        self.assertNotEqual(catalog_imports.claim(rt,batches=True)['lease'],j['lease'])
