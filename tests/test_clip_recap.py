"""Recap production and automatic handoff in isolated stores, with no network writes."""
import json
from datetime import datetime
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
from unittest import TestCase, mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "features"))
from ai_video_editing import runtime, youtube_material
from clip_batches import recap_board as boards, recap, recut, recut_publish as pub
from clip_batches.sources import Sources
from clip_batches.store import Store, TZ
from clip_batches.api import api


def template(cat="moboreels"):
    return dict(name="English recap", product_id=boards.PRODUCTS[cat][0], catalog=cat, mode="independent",
                languages=["en"], style=boards.STYLE, distribution="total", enabled=True, free_only=True,
                intake="auto", min_seconds=300, max_seconds=320, recut=dict(daily=1, scheduled=False))


class Recaps(TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.actor = dict(name="editor", user_id="u", tenant_key="t", admin=False)
        src = Sources(SimpleNamespace(platform=SimpleNamespace(DB_NAME="fake")))
        src.products = lambda a: [dict(id=v[0], catalog=k, name=k) for k,v in boards.PRODUCTS.items()]
        src._lookup = lambda cat, kind, ids, languages=(): {
            k: [dict(cid=cid, language="en", title="Story "+k, app="a", country="us", episodes="1,2,3",
                     free=0 if k=="none" else 2) for cid in (["a"+k, "z"+k] if cat=="moboreels" else [k])]
            for k in ids}
        self.store = Store(Path(tmp.name)/"b", src)
        youtube_material.setup(self.store)
        self.date = datetime.now(TZ).date()
        def entries(cat, day):
            return ("today", {"A":["zA"],"B":["zB"],"none":["none"]}, {"A":2,"B":80} if cat=="dramawave" else {})
        for mod, name, fn in [(boards, "board", entries), (pub, "actor_for", lambda *args: self.actor),
                              (pub, "templates", lambda *args, **kw: [dict(id="55", name="Mobo X" if kw.get("mobo")
                               else "DW FB", version=5, minimum=300, maximum=314, active=True)])]:
            tool = mock.patch.object(mod, name, fn)
            tool.start()
            self.addCleanup(tool.stop)

    def call(self, path, body=None):
        return api(self.store, self.actor, "GET" if body is None else "POST", path, body)

    def order(self, cat="moboreels", lane="", scheduled=False):
        data = template(cat)
        data["recut"].update(channel=lane, template="55" if lane else "", scheduled=scheduled)
        cfg = self.call("/templates", dict(data, destination_version=5))
        snap = self.call("/preview", dict(template_id=cfg["id"], version=1))
        opts = snap["items"]
        self.assertEqual([(v["id"], v["count"], v["episodes"]) for v in opts], [("A",1,2),("B",0,2)])
        self.assertEqual(opts[0]["content_id"], "zA" if cat=="moboreels" else "A")
        req = dict(operation_id="one", token=snap["token"], items=[dict(key=opts[0]["key"], count=1)])
        bid = self.call("/batches", req)["id"]
        self.assertEqual(bid, self.call("/batches", req)["id"])
        self.assertEqual(self.call("/batches/"+bid)["template"]["max_seconds"],314 if lane else 320)
        return cfg, bid

    def test_prefer_new_and_manual_slot(self):
        cfg,bid = self.order("dramawave", scheduled=True)
        next_ = self.call("/preview", dict(template_id=cfg["id"], version=1))["items"]
        self.assertEqual([v["rank"] for v in next_ if v["count"]], [80])
        for _ in range(2):
            with mock.patch.object(recut.recut_schedule, "times", return_value=[(1,"00:00")]):
                recut.due(self.store, datetime.now(TZ))
        with self.store.db() as db:
            self.assertEqual(sorted(r[0] for r in db.execute("select slot from recut_run")), [-1,1])

    def test_setup_cannot_publish_or_switch_product(self):
        base = template()
        for change in [dict(product_id=3214),dict(free_only=False),dict(recut=dict(channel="tt",template="55")),
                       dict(recut=dict(channel="x",template="55"),destination_version=4)]:
            with self.assertRaises(runtime.Fault):
                self.call("/templates",dict(base, **change))
        self.call("/templates", base)
        recut.due(self.store, datetime.now(TZ).replace(hour=23,minute=59))
        self.assertEqual(self.call("/batches")["items"], [])

    def delivery(self, cat, lane):
        cfg, bid = self.order(cat, lane)
        with self.store.db(True) as db:
            row = db.execute("""select r.*,b.config,b.owner,t.config as current from recut_run r join batches b
                             on b.id=r.bid join templates t on t.id=r.template where r.bid=?""",(bid,)).fetchone()
            target, data = db.execute("select id,target from targets where batch=?",(bid,)).fetchone()
            cid=json.loads(data)["content_id"]
            db.execute("update targets set done=1")
            db.execute("insert into outputs(id,target,output,intake) values('o',?,?,'sent')",
                       (target,runtime.packed(dict(status="ready",script="s"))))
            snap=dict(drama=dict(product=cat,content_id=cid,language="en",product_id=cfg["product_id"]),
                      request=dict(app_id=cfg["product_id"],content_id=cid))
            db.execute("""insert into ai_youtube_final_material(task_id,owner,version,sha256,snapshot,state,
                          material_id,receipt_id,created) values('o','a',1,'sha',?,'unknown','889','r',0)""",
                       (runtime.packed(snap),))
        with mock.patch.object(pub,"submit",side_effect=TimeoutError()) as submit:
            recut.handoff(self.store,row)
            submit.assert_not_called()
            with self.store.db(True) as db:
                db.execute("update ai_youtube_final_material set state='ready'")
            recut.handoff(self.store,row)
            recut.handoff(self.store,row)
            self.assertEqual(submit.call_count,1)
            args=submit.call_args.args
            self.assertEqual(args[2:5],(lane,"55",5))
            self.assertTrue(args[5].startswith("moborecap_" if cat=="moboreels" else "dwcut_"))
            self.assertEqual(args[6],[["889",cid]])
            self.assertEqual(self.call("/batches/"+bid)["automation"]["deliveries"][0]["state"],"核对中")

    def test_mobo_handoff(self):
        self.delivery("moboreels","x")

    def test_dw_handoff(self):
        self.delivery("dramawave","fb")


class Timeline(TestCase):
    def test_chronology_audio_and_duration(self):
        events = [dict(a=i*450,b=(i+1)*450,episode=1,source_id="a",story="action",id=i+1,
                       sound=[i*450+320,i*450+420],line="Ok.") for i in range(50)]
        parts = recap.chapters(events,9300)
        def fake(text,at,frames,folder):
            return b"01"*(frames*800),[dict(start=recap.ms(at),end=recap.ms(at+frames),text=text)]
        with mock.patch.object(recap,"voice",side_effect=fake):
            clips,cues,_,frames=recap.assemble(parts,{p["id"]:"VO" for p in parts},None)
        self.assertEqual(frames,9300)
        self.assertTrue(any(not c["mute"] for c in clips))
        self.assertEqual(cues[-1]["end"],310000)
        self.assertTrue(all(a["end_ms"]<=b["start_ms"] for a,b in zip(clips,clips[1:])))
        self.assertEqual(sum(round(c["end_ms"]*.03)-round(c["start_ms"]*.03) for c in clips),9300)
        self.assertEqual(round(recap.BASE_WPM*1.3),256)

    def test_measured_pace_and_dialogue(self):
        # A short final draft should not be stretched to fill the original budget.
        parts = [dict(id=i, frames=300, voice=[({},0,500)], live=({},500,620)) for i in range(22)]
        lines = {i:"word "*42 for i in range(22)}
        total = recap.fit_pace(parts,lines,dict(voice_rate=1.30,min_seconds=300,max_seconds=320))
        self.assertTrue(9000<=total<=9600)
        self.assertAlmostEqual(924*1800/(total-22*120),256.1,places=1)
        self.assertTrue(all(p["live"][1:]==(500,620) for p in parts))
        pauses,words=recap.tighten([dict(start=0,end=200),dict(start=950,end=1200)])
        self.assertEqual(pauses,[(340,835)])
        self.assertEqual(words[-1]["start"],455)

    def test_limits(self):
        with self.assertRaises(recap.SmartError):
            recap.chapters([dict(a=0,b=300)],9300)

    def test_rank_is_current_exact_and_english(self):
        from datetime import date
        import sqlite3
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"rank.sqlite3"
            c=sqlite3.connect(path)
            c.execute("create table snapshots(date,fetched_at,payload)")
            rows=[dict(rank=r,series_key=str(r),date="2026-12-31",language_code=lang)
                  for r,lang in [(100,"en"),(1,"ja"),(101,"en"),(2,"en")]]
            c.execute("insert into snapshots values('2026-12-31','now',?)",(json.dumps(dict(list=rows)),))
            c.commit()
            c.close()
            with mock.patch.object(boards,"DRAMA",path):
                self.assertEqual(list(boards.board("dramawave",date(2026,12,31))[1]),["2","100"])
                with self.assertRaises(runtime.Fault):
                    boards.board("dramawave",date(2027,1,1))
