import hashlib
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from urllib.parse import urlencode
from unittest.mock import patch,Mock

from features.tt_landing import collect, outcomes, report
from features.yt_landing import routes as r, analytics as a, pages,server


CID='abcdefghijk'
CHANNEL='UC'+'a'*22
TASK='f'*32
FIELDS=dict(c='YouTube*test',af_c_id=TASK,af_adset='Drama',af_adset_id=CHANNEL,
            af_ad='Cut',af_ad_id='9824',af_dp=CID,af_channel='92')
TARGET=r.BASE+'?'+urlencode(FIELDS)
VISIT='1'*32
KEY=hashlib.sha256((VISIT+'|Search|code_exact|TB12|'+CID).encode()).hexdigest()[:24]
WHEN=outcomes.window('2026-12-15')[0]+120
TAG='-yl1-'+KEY


def setup(db):
    db.executescript("""
    CREATE TABLE youtube_auto_preparation(id,tenant,owner,body);
    CREATE TABLE drama_youtube_publish(id,public_status,video_id,content_id,preparation_id,channel_id,
               source_material_id,video_state,privacy_status,video_published_at_utc);
    """)
    db.execute("INSERT INTO youtube_auto_preparation VALUES (?, 'acme', 'anne', '{}')",(TASK,))
    db.execute("""INSERT INTO drama_youtube_publish VALUES (41, 'succeeded', 'D0YAjQ024Sc', ?, ?, ?,
        '9824','published', 'public', '2026-12-15T00:00:02Z')""",(CID,TASK,CHANNEL))
    db.commit()


def fixture(path):
    with closing(sqlite3.connect(path)) as db:
        setup(db)
        db.execute("""CREATE TABLE youtube_shorts_code(code,task_id,ledger_id,channel_id,content_id,material_id,template_id,long_url)""")
        db.execute("INSERT INTO youtube_shorts_code VALUES ('TB12',?,41,?,?,'9824','9',?)",(TASK,CHANNEL,CID,TARGET))
        db.commit()
    return r.export(path)


def request(second,target,method='GET',suffix=''):
    return (f'198.51.100.9 - - [15/Dec/2026:00:00:{second:02d} +0000] "{method} {target} HTTP/2.0" '
            f'{200 if method=="GET" else 204} 56 "-" "Mobile Safari" "-"{suffix}\n').encode()


class Isolation(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.main=self.root/'yt.sqlite3'
        self.data=fixture(self.main)

    def test_export(self):
        self.assertEqual(set(self.data['codes']),{'TB12'})
        with closing(sqlite3.connect(self.main)) as db:
            db.execute("UPDATE drama_youtube_publish SET public_status='pending'")
            db.commit()
            self.assertFalse(r.export(self.main)['codes'])
            db.execute('DROP TABLE youtube_shorts_code')
            db.commit()
            self.assertEqual(r.export(self.main),dict(tenant='acme',codes={}))

    def test_routes(self):
        def resolve(query,source='Search'):
            return r.resolve(query,source,'UC'+'b'*22,self.data['codes'],lambda cid:dict(content_id=cid,title='Test'))
        self.assertIsNone(resolve('A09G'))
        self.assertEqual(resolve('tb12')['target_url'],TARGET)
        for other in [TARGET.replace('2284','2250'),TARGET+'&af_c_id=another',TARGET+'#other']:
            with self.assertRaises(ValueError):r.fields(other)
        self.assertIn('YouTubeFeatured',resolve(CID,'Featured')['target_url'])
        with self.assertRaises(ValueError):resolve('TB12','Featured')

    def test_scope_and_bills(self):
        page=request(3,'/yt',suffix=f' "yt=abc_c:{VISIT}" "eo=-"')
        action=request(5,f'/api/public/yt-landing/event?event=continue&entry=/yt&visit={VISIT}&source=Search&q=TB12&cid={CID}&mode=code_exact&tl={KEY}','POST')
        tt=page.replace(b'/yt',b'/tt').replace(b'yt=',b'tt=')
        self.assertIsNone(a.project(tt,b'k',{}))
        self.assertIsNone(collect.project(page,b'k',{}))
        log=self.root/'example.log'
        log.write_bytes(tt+page+action)
        route=self.data['codes']['TB12']
        dbfile=self.root/'events.sqlite3'
        with closing(collect.database(dbfile)) as db:
            with db:db.execute("INSERT INTO instrumentation VALUES ('2026-12-15T00:00:01Z',NULL)")
            for _ in range(2):
                collect.ingest(db,log,b'k',{'TB12':('41',CID,route['route'],route['published'])},
                               targets=a.TARGETS,projector=a.project)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM event').fetchone()[0],2)
        event=outcomes.exit_index(dbfile)[KEY]
        self.assertTrue(a.match(self.data['codes'],event,route['route'],'92'))
        self.assertFalse(a.match(self.data['codes'],event,route['route'],'TT'))
        reader=Mock()
        base=dict(label=TAG,channel='92',installed=WHEN,cid=TASK,name=FIELDS['c'],ts=WHEN,
                  t0=0,identity='test',units=0,event='install')
        reader.query.return_value=[base,dict(base,event='af_purchase',units=10100),dict(base,event='ad_revenue',units=25),
                                   dict(base,identity='other',label='-tl1-'+KEY)]
        with patch.object(a,'DB',dbfile),patch.object(a,'ROOT',self.root),patch.object(a,'routes',lambda:self.data),patch.object(a,'Reader',lambda env:reader):
            with patch.object(a,'datetime') as time:
                time.now.return_value=outcomes.datetime(2026,12,15)
                self.assertEqual(a.refresh()['activations'],1)
            query=dict(start=['2026-12-15'],end=['2026-12-15'])
            amount=lambda owner,role:a.render(dict(user_id=owner,tenant_key='acme',role=role),query)['experiment'][2]['metrics']['revenue']
            self.assertEqual(amount('admin','admin'),1.0125)
            self.assertIsNone(amount('other','user'))
            self.assertEqual(amount('anne','user'),1.0125)
        self.assertIn("site_id='2284'",reader.query.call_args.args[0][0])

    def test_script_isolation(self):
        self.assertNotIn(b'/api/public/tt',pages.SCRIPT)
        self.assertIn(b'/api/public/yt-code',pages.SCRIPT)
        self.assertNotIn(b'-tl1-',pages.SCRIPT)
        self.assertIn(b'-yl1-',pages.SCRIPT)
        self.assertIn(b'/2284/',pages.SCRIPT)
        with self.assertRaises(server.Denied):
            server.process(server.REPORT,{})


    def test_report_skips_tools_and_orphans(self):
        for key in ('tools','ungrouped','warmup'):
            self.assertIsNone(a.scoped({'variant':key},None,None,None))

    def test_rollback_preserves_only_known_tt_asset_versions(self):
        import sys
        ops=Path(__file__).resolve().parents[1]/'ops'/'yt-landing'
        with patch.object(sys,'path',[str(ops)]+sys.path):
            from deploy import revert_bytes
        old=b'<script src="/tt-landing-report.js?v=old"></script>'
        new=old+b'<section id="yt-landing"></section>'
        row=dict(file='social-analytics.html',before=hashlib.sha256(old).hexdigest(),
                 after=hashlib.sha256(new).hexdigest())
        expected=old.replace(b'old',b'new-1')
        self.assertEqual(revert_bytes(row,old,new.replace(b'old',b'new-1')),expected)
        self.assertEqual(revert_bytes(row,old,expected),expected)
        for original,current in [(old,new+b'unrelated'),(old+b'unverified',new)]:
            with self.assertRaises(RuntimeError):
                revert_bytes(row,original,current)


if __name__=='__main__': unittest.main()
