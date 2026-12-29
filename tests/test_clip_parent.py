"""Original ad only, ordered edits and safe recovery after a committed render."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"features"))
from ai_video_editing.runtime import Runtime, Fault
from clip_batches import parent_edit, engine, store


class Parent(unittest.TestCase):
    def setUp(self):
        self.params = dict(style="dw_recut", name="paid", enabled=False, catalog="dramawave",
                           product_id=3214, languages=[], mode="independent", distribution="total",
                           intake="auto", free_only=False, min_seconds=600, max_seconds=1200,
                           recut=dict(source="paid_top",channel="x",template="1"))

    def test_duration_is_per_parent(self):
        cfg=store.normalize(self.params)
        self.assertEqual((cfg["edit_mode"],cfg["min_seconds"],cfg["max_seconds"]),("parent_v1",0,1200))
        with self.assertRaises(Fault):
            store.normalize(dict(self.params,max_seconds=1201))
        old=store.normalize(dict(self.params,recut=dict(source="x"),languages=["en"]))
        self.assertNotIn("edit_mode",old)
        self.assertEqual(old["min_seconds"],600)

    def test_original_order_and_cap(self):
        for length in [53,142,1420]:
            segments, _, ms=parent_edit.timeline([i*1000 for i in range(length+1)],
                dict(safe=True,remove=[[16,17,"reaction"],[32,32,"pause"]]),1199000)
            self.assertEqual(segments[0],dict(start_ms=0,end_ms=16000))
            self.assertEqual(segments[1],dict(start_ms=18000,end_ms=32000))
            self.assertEqual(segments[2]["start_ms"],33000)
            self.assertLessEqual(ms,1199000)
            self.assertGreater(ms,min(length*1000,1199000)-4000)

    def test_shot_framing_preserves_cut_and_parent_association(self):
        from clip_batches import parent_video
        from unittest.mock import Mock
        import hashlib
        edges=list(range(0,10001,1000))
        kept,_,duration=parent_edit.timeline(edges,dict(safe=True,remove=[[4,4,'反应']]),10000)
        shots=[1700,3900,5700,7500]
        pieces=parent_edit.framing(kept,shots,edges,[[0,108],[2,106],[3,104],[6,105],[7,125],['x',109]])
        self.assertEqual(parent_edit.story_long.output_ms(pieces),duration)
        self.assertEqual([(p['start_ms'],p['end_ms'],p['zoom_percent']) for p in pieces if 'zoom_percent' in p],
                         [(1700,4000,106),(5700,7500,105)])
        rt=Mock()
        rt.asset.return_value=dict(series_code='dw-ad-11',sha256='h')
        ref=dict(id='a',sha256='h',mid='11',source_key='k',location=hashlib.sha256(b'url').hexdigest())
        def verify(clips):
            return parent_video.association(rt,None,None,None,dict(parent=ref,input_id='11'),
                dict(clips=[dict(p,source_id='a',mute=False) for p in clips]))
        with patch.object(parent_video,'url_for',return_value='url'):
            self.assertEqual(verify(pieces)['source_key'],'k')
            for bad in (pieces[:2],pieces+[pieces[0]]):
                with self.assertRaises(Fault):
                    verify(bad)

    def test_original_and_safety(self):
        for response in (dict(safe=True,remove=[]),dict(safe=True,remove=[[0,1,"intro"]]),
                         dict(safe=False,remove=[[3,4,"skip"]]),dict(safe=True,remove=[[10,10,"end"]])):
            with self.assertRaises(Fault):
                parent_edit.timeline([i*1000 for i in range(12)],response,12000)

    def test_recovery_does_not_replan_or_import_episodes(self):
        with tempfile.TemporaryDirectory() as folder:
            rt=Runtime(folder)
            actor=dict(user_id="u",tenant_key="t")
            path=Path(folder)/"movie.mp4"
            path.write_bytes(b"source")
            with patch("ai_video_editing.runtime.probe",return_value=dict(duration_ms=50000,has_audio=True)):
                asset=rt.import_asset(path,"hash","movie.mp4","dw-ad-2",actor)
            target=dict(parent=dict(id=asset["id"],sha256="hash"),key="key",episodes=[],id="target",
                        catalog="dramawave",count=1,input_id="2",channel_max_seconds=1199)
            unit=dict(id="cb_parent", clips=[dict(source_id=asset["id"],start_ms=a,end_ms=b)
                                            for a,b in [(0,10000),(12000,50000)]])
            e=engine.Engine(rt)
            cfg=store.normalize(self.params)
            with patch.object(parent_edit,"plan",return_value=(unit,dict(duration_ms=48000))) as plan, \
                 patch.object(e,"_sources",side_effect=AssertionError):
                first=e.step(actor,cfg,target,{})
                second=e.step(actor,cfg,target,first["state"])
                replay=e.step(actor,cfg,target,first["state"])
                plan.assert_called_once()
                self.assertEqual(second["outputs"],replay["outputs"])
                self.assertEqual(1,len(second["outputs"]))
                with rt.db() as db:
                    self.assertEqual(1,db.execute("select count(*) from tasks").fetchone()[0])
                    self.assertEqual(0,json.loads(db.execute("select unit_data from tasks").fetchone()[0])["clips"][0]["start_ms"])
