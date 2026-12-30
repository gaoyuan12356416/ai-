import sys
import unittest
from pathlib import Path
from unittest.mock import Mock
import tempfile
import json
import sqlite3
from contextlib import closing

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'features'))
from clip_batches import netshort_copy as copy,netshort_evidence as evidence,netshort as source
from ai_video_editing.runtime import Fault

MEDIA=dict(material_id='1024',language='en',description='A husband refuses his bride a room.')
DEST=dict(external='1023',comment=True)
URL='https://ai.yingliangads.com/n/abcdefghijklmnop'
BEATS=dict(angle='His secret',opening='He had a room for every guest.',turn='Why was one off limits to his bride?',
           motif='romance',hooks=['to learn what he hid'],tags=['FirstLove','Wedding'])


class CopyTests(unittest.TestCase):
    def test_render_and_language(self):
        self.assertEqual(set(copy.VIDEO_CUE),{v[0] for v in source.LOCALES.values()})
        for lang in copy.VIDEO_CUE:
            self.assertTrue(copy.story.click_prefix(lang))
        for lane in ('x','fb'):
            n=2 if lane=='x' else 3
            model=Mock(return_value=dict(BEATS,tags=['FirstLove','Wedding','Drama'][:n]))
            f,_=copy.generate(model,MEDIA,lane,DEST,[])
            body=copy.render(MEDIA,lane,DEST,f,URL)['body']
            self.assertEqual(body.splitlines()[:4],[URL,'👆 watch full now to learn what he hid','',BEATS['opening']])
            self.assertIn('♡ '+BEATS['turn'],body)
            self.assertEqual(body.count('https'),1)
            self.assertEqual(body.count('#'),n)
            self.assertNotIn('1023',model.call_args.args[0])
        self.assertEqual(copy.validate('x',dict(body='a'*256),DEST)['body'],'a'*256)
        with self.assertRaises(Fault): copy.validate('x',dict(body='字'*129),DEST)

    def test_no_cosmetic_repeats(self):
        f,_=copy.generate(Mock(return_value=BEATS),MEDIA,'x',DEST,[])
        model=Mock(side_effect=[dict(BEATS,motif='magic',tags=['Bride','Ring']),
                               dict(BEATS,opening="His bride wasn't allowed inside.")])
        other,_=copy.generate(model,MEDIA,'x',DEST,[f['body']])
        self.assertEqual(model.call_count,2)
        self.assertNotEqual(copy.key(f['body']),copy.key(other['body']))
        for v in ('Other brand: MoboReels','DramaWave','http://bad.test','click bad.com','{{m_url}}','www.bad.link'):
            with self.assertRaises(Fault): copy.generate(Mock(return_value=dict(BEATS,opening=v)),MEDIA,'x',DEST,[])

    def test_scoped_facts(self):
        with tempfile.TemporaryDirectory() as root:
            path=Path(root)/'editor.sqlite3'
            with closing(sqlite3.connect(path)) as c,c:
                c.executescript("""CREATE TABLE tasks(id,owner,version,status,unit_data,meta);
                    CREATE TABLE editor_source_jobs(id,owner,status,result,snapshot);
                    CREATE TABLE assets(id,owner,sha256);""")
                c.execute("INSERT INTO tasks VALUES('t','owner',2,'completed',?,?)",(
                    json.dumps(dict(clips=[dict(source_id='a',start_ms=100,end_ms=500)])),json.dumps(dict(sha256='hash'))))
                def moment(start,end,text):
                    return dict(start_ms=start,end_ms=end,engine='multimodal',transcript=text)
                result=dict(engine='multimodal',candidates=[moment(0,150,'before'),moment(100,500,'in'),moment(420,600,'after')])
                c.execute("INSERT INTO editor_source_jobs VALUES('j','owner','succeeded',?,?)",
                          (json.dumps(result),json.dumps(dict(_stamp='sha'))))
                c.execute("INSERT INTO assets VALUES('a','owner','sha')")
            jobs={'1':dict(id='j',asset_id='a')}
            self.assertEqual(evidence.included(path,'owner','t','hash',2,jobs),[dict(scene='',words='in')])
            self.assertFalse(evidence.included(path,'owner','t','changed',2,jobs))
            self.assertFalse(evidence.included(path,'other','t','hash',2,jobs))

    def test_youtube_copy(self):
        out=copy.render(MEDIA,'youtube',DEST,dict(title='Their room',description='Story',comment='Why?'),URL)
        self.assertNotIn(URL,out['title'])
        self.assertEqual(out['description'].splitlines()[0],out['comment'].splitlines()[0])
        self.assertEqual(out['description'].count(URL),1)
        self.assertEqual(out['comment'].count(URL),1)
        self.assertFalse(copy.render(MEDIA,'youtube',dict(comment=False),dict(title='A',description='B'),URL)['comment'])
