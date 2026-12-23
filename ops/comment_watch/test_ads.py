import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import engine
import ads_source as src

class Fixture(unittest.TestCase):
    def setUp(self):
        root=tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        base=Path(root.name)/'fb-ads'
        (base/'fb').mkdir(parents=True)
        (base/'policy').mkdir()
        p=base/'policy/rules.json'
        p.write_text('{"start":10000,"version":1,"domains":["own.com"]}')
        ctx=patch.multiple(engine,BASE=base,POLICY=p)
        ctx.start()
        self.addCleanup(ctx.stop)
        self.db=src.setup()
        self.addCleanup(self.db.close)
        self.products=src.family([(1479,0,803),(979,0,803),(9722,1479,803),(3509,9722,803),(7890,0,803)])
        self.data={'12345':('act_9999',5),'12346':('act_9999',6)}
        self.rows=[(k,'act_9999','3509',17,1) for k in self.data]

    def put(self,records):
        src.persist(self.db,list(src.identify(self.data,records,self.products,src.day())))

    def story(self,post='45678_67890'):
        return {k:dict(id=k,account_id='9999',creative=dict(actor_id='45678',effective_object_story_id=post))
                for k in self.data}

class AdTest(Fixture):
    def test_match(self):
        self.put([*self.rows,('12345','act_9999','7890',17,1)])
        self.assertEqual([tuple(x) for x in self.db.execute('select aid,brand,operator from ads')],[('12346','1479','803')])
        self.put([('12345','act_9998','979',17,-1)])
        self.assertEqual(self.db.execute('select count(*) from ads').fetchone()[0],1)
        self.put([('12345','act_9999','979',17,-1)])
        self.assertEqual(tuple(self.db.execute("select brand,operator from ads where aid='12345'").fetchone()),('979','17'))

    def test_map(self):
        self.put(self.rows)
        ads=self.db.execute('select * from ads').fetchall()
        src.map_rows(self.db,ads,self.story('33333_45678'),'')
        self.assertFalse(self.db.execute('select * from posts').fetchall())
        src.map_rows(self.db,ads,self.story(),'')
        self.assertEqual(self.db.execute('select count(*) from posts').fetchone()[0],1)
        src.map_rows(self.db,ads,self.story('45678_99999'),'')
        self.assertEqual(self.db.execute("select count(*) from ads where post='45678_67890'").fetchone()[0],0)
        self.assertEqual(self.db.execute("select count(*) from history").fetchone()[0],4)
