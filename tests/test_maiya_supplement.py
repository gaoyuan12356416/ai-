"""A previously delivered timeline must be unchanged by a supplementary high point."""
from pathlib import Path
from unittest.mock import patch, Mock
import json
import sys
import tempfile
import unittest
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "features"),str(ROOT / "ops" / "clip-batches")]
from ai_video_editing.runtime import packed,owner,Fault
from clip_batches import engine,netshort
from clip_batches.processing import editor_actor
from clip_batches.store import Store
from netshort_supplement import supplement


class Replan(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.actor = dict(tenant_key="demo",user_id="qa",admin=False)
        p = patch.object(netshort, "authorize", return_value=self.actor)
        p.start()
        self.addCleanup(p.stop)
        sources = Mock()
        sources.verify_range.return_value=[1,2,3]
        self.store = Store(Path(temp.name)/"orders.db",sources)
        self.cfg = dict(product_id=3731, catalog="netshort", style="long", free_only=True,
                        highlight_opening=True,mode="independent",intake="auto",variants=1,
                        min_seconds=300,max_seconds=1200)
        self.target = dict(id="t",catalog="netshort",key="key",input_id="drama",episodes=[1,2,3],
                           title="Title",language="en",count=2,verified=True)
        ident = engine._digest([owner(editor_actor(self.actor)),"t","netshort","key",[1,2,3],2,self.cfg])
        first = dict(script="original",task_id="old",opening_hash="hook",
                     body_frames=[[2,0,5400],[3,0,5400]])
        self.state = dict(identity=ident,items=[first],offset=3,attempt=0,skipped={},
                          jobs={str(k):dict(id=str(k),asset_id=str(k)) for k in (1,2,3)},
                          screens={str(k):dict(body_ok=True,hooks=[],stamp=str(k)) for k in (1,2,3)})
        with self.store.db(True) as db:
            db.execute("insert into batches values(?,?,?,?,?,?,?,?)",("b",owner(self.actor),packed(self.actor),
                       packed(self.cfg),"date","op","digest","token"))
            db.execute("insert into targets(id,batch,target,state,done,error) values(?,?,?,?,1,'short')",
                       ("t","b",packed(self.target),packed(self.state)))
            db.execute("insert into outputs(id,target,output,intake) values('old','t','{}','sent')")
            db.execute("""insert into ai_youtube_final_material
                        (task_id,owner,version,sha256,snapshot,state,material_id,receipt_id,created)
                        values ('old','user',1,'oldhash','{}','ready','22','33',0)""")
        self.rt=Mock()
        self.rt.asset.side_effect=lambda aid,private:dict(id=aid,sha256=aid,duration_ms=180000)
        def job(rt,actor,jid):
            data=dict(engine="multimodal",candidates=[dict(start_ms=90000,end_ms=94000,anchor_ms=92000,tag="turn")])
            return dict(status="succeeded",snapshot=packed(dict(_stamp=jid)),result=packed(data))
        for obj,field,action in [
            (engine.smart_api,"snapshot",lambda a:dict(_stamp=a["id"],source_id=a["id"],duration_ms=180000,
                                                        title="x",series_code="demo")),
            (engine.source_jobs,"read",job),(engine.story_long,"profile",lambda *args:None),
        ]:
            p=patch.object(obj,field,side_effect=action);p.start();self.addCleanup(p.stop)
        self.review=dict(bid="b",series="drama",episode=2,sha256="2",
                         hooks=[dict(origin="second_review",start_ms=90000,end_ms=94000,anchor=90000,
                                     reason="证据",score=95)],
                         review=dict(openings=[dict(score=95,reason="证据")]))

    def call(self,apply=True):
        return supplement(self.store,self.rt,self.actor,"b","t",[self.review],apply=apply)

    def test_preserve_and_add_once(self):
        self.assertEqual(len(self.call(False)["preview"]),1)
        self.assertEqual(self.call()["added"],1)
        with self.store.db() as db:
            row=db.execute("select * from targets where id='t'").fetchone()
            state=json.loads(row["state"])
            self.assertEqual(state["items"],self.state["items"])
            self.assertEqual((state["offset"],state["attempt"],row["done"]),(0,1,0))
            self.assertEqual(tuple(db.execute("select material_id,receipt_id from ai_youtube_final_material").fetchone()),("22","33"))
        with self.assertRaises(Fault):self.call()

    def test_no_unknown_receipt_or_review_change(self):
        self.review["sha256"]="other"
        with self.assertRaises(Fault):self.call()
        self.review["sha256"]="2"
        with self.store.db(True) as db:
            db.execute("update ai_youtube_final_material set state='unknown'")
        with self.assertRaises(Fault):self.call()
        with self.store.db(True) as db:
            db.execute("update ai_youtube_final_material set state='ready'")
            self.state["screens"]["2"]["body_ok"]=False
            db.execute("update targets set state=?",(packed(self.state),))
        self.assertEqual(self.call()["added"],0)

    def test_timed_cut_matches_scene_and_preserves_previous_delivery(self):
        args = self.store,self.rt,self.actor,"b","t",[self.review]
        timing = dict(seconds=340,episode=1,start_ms=24000)
        with patch.object(engine, "_render",return_value=dict(items=[dict(task_id="new")])) as render:
            with self.assertRaises(Fault):
                supplement(*args,timing=dict(timing,start_ms=23500),apply=True)
            with self.assertRaises(Fault):
                supplement(*args,timing=dict(timing,seconds=290),apply=True)
            self.assertEqual(len(supplement(*args,timing=timing)["preview"]),1)
            render.assert_not_called()
            self.assertEqual(supplement(*args,timing=timing,apply=True)["added"],1)
            self.assertEqual(supplement(*args,timing=timing,apply=True)["added"],0)
            render.assert_called_once()
        with self.store.db() as db:
            row=db.execute("select * from targets where id='t'").fetchone()
            self.assertEqual([r["task_id"] for r in json.loads(row["state"])["items"]],["old","new"])
            self.assertEqual(row["done"],0)
