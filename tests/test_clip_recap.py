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
        def entries(cat, day, **kwargs):
            return ("today", {"A":["zA"],"B":["zB"],"none":["none"]}, {"A":2,"B":80} if cat=="dramawave" else {})
        for mod, name, fn in [(boards, "board", entries), (pub, "actor_for", lambda *args: self.actor),
                              (pub, "templates", lambda platform,who,lane,**kw: [dict(id="55",
                               name=("Mobo " if kw.get("mobo") else "DW ")+lane.upper(),
                               version=5, minimum=300, maximum=314, active=True)])]:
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
        frozen = self.call("/batches/"+bid)["template"]
        self.assertEqual(frozen["max_seconds"],314 if lane else 320)
        self.assertEqual((cfg["voice_rate"], frozen["voice_rate"]), (1.15, 1.15))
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

    def multiple(self, cat="dramawave", *, scheduled=False):
        lanes = ["fb", "x"] + ([] if cat == "moboreels" else ["tt"])
        return dict(template(cat), max_materials=1, destination_versions={lane:5 for lane in lanes},
                    recut=dict(daily=2, scheduled=scheduled,
                               targets=[dict(channel=lane, template="55") for lane in lanes]))

    def test_multiple_bindings_versions_and_durations(self):
        data = self.multiple()
        targets = data["recut"]["targets"]
        for change in (dict(recut=dict(targets=targets[:1]*2)),
                       dict(destination_versions=dict(fb=5, x=4, tt=5)),
                       dict(destination_versions=dict(fb=5, x=5)),
                       dict(catalog="moboreels", product_id=3642)):
            with self.assertRaises(runtime.Fault):
                self.call("/templates",dict(data, **change))
        def destination(platform,who,cfg):
            lane = cfg["recut"]["channel"]
            return dict(id="55", name=lane, version=5, minimum=306 if lane=="x" else 300,
                        maximum=312 if lane=="tt" else 320)
        with mock.patch.object(pub,"resolve",side_effect=destination):
            saved = self.call("/templates", data)
            snap = self.call("/preview",dict(template_id=saved["id"],version=1))
            self.assertEqual(snap["board_summary"]["selected"],1)
            req = dict(token=snap["token"],operation_id="a",items=[dict(key=i["key"],count=1) for i in snap["items"]])
            with self.assertRaisesRegex(runtime.Fault,"上限"):
                self.call("/batches",req)
            req["items"].pop()
            bid = self.call("/batches",req)["id"]
            batch = self.call("/batches/"+bid)
            self.assertEqual((batch["template"]["min_seconds"], batch["template"]["max_seconds"]),(306,312))
            self.assertEqual(saved["max_seconds"],320)
            with self.assertRaises(runtime.Fault):
                self.call("/templates",dict(template("dramawave"), id=saved["id"], version=1))
            cleared = self.call("/templates",dict(saved,recut=dict(targets=[])))
            self.assertFalse(cleared.get("destinations") or cleared["recut"]["channel"])
        with mock.patch.object(pub,"resolve",side_effect=[dict(version=5,maximum=305),
                                                           dict(version=5,minimum=306),dict(version=5)]):
            with self.assertRaisesRegex(runtime.Fault,"共同"):
                self.call("/templates",data)

    def ready_row(self, cfg, bid, state="ready"):
        with self.store.db(True) as db:
            row = db.execute("""select r.*,b.config,b.owner,t.config as current from recut_run r join batches b
                             on b.id=r.bid join templates t on t.id=r.template where r.bid=?""",(bid,)).fetchone()
            target, data = db.execute("select id,target from targets where batch=?",(bid,)).fetchone()
            cid=json.loads(data)["content_id"]
            db.execute("update targets set done=1")
            db.execute("insert into outputs(id,target,output,intake) values('o',?,?,'sent')",
                       (target,runtime.packed(dict(status="ready",script="s"))))
            snap=dict(drama=dict(product=cfg["catalog"],content_id=cid,language="en",product_id=cfg["product_id"]),
                      request=dict(app_id=cfg["product_id"],content_id=cid))
            db.execute("""insert into ai_youtube_final_material(task_id,owner,version,sha256,snapshot,state,
                          material_id,receipt_id,created) values('o','a',1,'sha',?,?,'889','r',0)""",
                       (runtime.packed(snap),state))
        return row, cid

    def multi_run(self, cat):
        cfg = self.call("/templates", self.multiple(cat,scheduled=True))
        with mock.patch.object(recut.recut_schedule,"times",return_value=[(1,"00:00")]):
            recut.due(self.store,datetime.now(TZ))
        batch, = self.call("/batches")["items"]
        self.assertEqual(batch["total"],1)
        row,_ = self.ready_row(cfg,batch["id"])
        return row

    def cycle(self):
        stop = mock.Mock()
        stop.is_set.side_effect = lambda: stop.wait.called
        with mock.patch.object(recut,'due'), mock.patch.object(recut.LOG,'exception',side_effect=AssertionError):
            recut.run(self.store,stop)

    def test_multi_partial_restart_and_receipts_do_not_resubmit_unknown(self):
        row = self.multi_run("dramawave")
        bid = row["bid"]
        # The owner stops between the first uncertain request and the next lane.
        with mock.patch.object(pub,"submit",side_effect=TimeoutError()) as send:
            cfg = json.loads(row["config"])
            first = boards.for_target(cfg,cfg["recut"]["targets"][0])
            recut.handoff_target(self.store,row,first,cfg,[["889","A"]],0,0)
            recut.stage(self.store,bid,"发布待核对")
            self.store = Store(self.store.path,self.store.sources)
            send.side_effect = [dict(run_id="X"),runtime.Fault("reject","拒绝",422)]
            self.cycle()
            self.cycle()
            self.assertEqual([c.args[2] for c in send.call_args_list],["fb","x","tt"])
            self.assertEqual(len({c.args[5] for c in send.call_args_list}),3)
            self.assertTrue(all(c.args[6]==[["889","A"]] for c in send.call_args_list))
        def receipt(lane, tid, key, pairs, who):
            self.assertEqual(tid,"55")
            self.assertEqual(key, next(c.args[5] for c in send.call_args_list if c.args[2]==lane))
            if lane=="fb":
                return None
            return dict(state="completed",published=1,unknown=0)
        with self.store.db(True) as db:
            db.execute("UPDATE recut_delivery SET updated=0")
        with mock.patch.object(pub,"receipt",side_effect=receipt) as read, mock.patch.object(pub,"submit") as resend:
            self.cycle()
            self.assertEqual({c.args[0] for c in read.call_args_list},{"fb","x"})
            resend.assert_not_called()
        status=self.call("/batches/"+bid)["automation"]
        self.assertEqual(status["stage"],"发布待核对")
        self.assertEqual({d["channel"]:d["state"] for d in status["deliveries"]},
                         {"fb":"核对中","x":"已发布","tt":"提交被拒"})

    def test_one_stale_mobo_binding_does_not_block_other_platform(self):
        row = self.multi_run("moboreels")
        with mock.patch.object(pub,"resolve",side_effect=[dict(version=6),dict(version=5)]), \
             mock.patch.object(pub,"submit",return_value=dict(run_id="X")) as send:
            for _ in range(2):
                recut.handoff(self.store,row)
            self.assertEqual(send.call_count,1)
            self.assertEqual(send.call_args.args[2],"x")
            self.assertTrue(send.call_args.args[5].startswith("moborecap_"))
        with self.store.db(True) as db:
            db.execute("UPDATE recut_delivery SET updated=0")
        with mock.patch.object(pub,"receipt",return_value=dict(state="completed",published=1,unknown=0)):
            self.cycle()
        status = self.call("/batches/"+row['bid'])["automation"]
        self.assertEqual(status["stage"],"部分发布")
        self.assertIn("FB",status["error"])

    def delivery(self, cat, lane):
        cfg, bid = self.order(cat, lane)
        row, cid = self.ready_row(cfg, bid, "unknown")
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


    def test_bounds_and_legacy_client(self):
        for a, b in ((300,1200), (None,None), (45,None), (None, 7200), (80,80)):
            cfg = self.call("/templates", dict(template(), min_seconds=a, max_seconds=b))
            self.assertEqual((cfg["min_seconds"],cfg["max_seconds"],cfg["languages"]), (a,b,[]))
            view = self.call("/preview", dict(template_id=cfg["id"], version=1))
            self.assertEqual(view["board_summary"]["selected"], 1)
        for a, b in ((0,None), (None,-1), (True,300), (301,300), (1.2,421)):
            with self.assertRaises(runtime.Fault):
                self.call("/templates", dict(template(), min_seconds=a, max_seconds=b))
        cfg = self.call("/templates", dict(self.multiple(), min_seconds=None, max_seconds=None))
        view = self.call("/preview", dict(template_id=cfg["id"],version=1))
        bid = self.call("/batches", dict(operation_id="cap", token=view["token"],
                        items=[dict(key=view["items"][0]["key"],count=1)]))["id"]
        saved = self.call("/batches/"+bid)["template"]
        self.assertEqual((saved["min_seconds"], saved["max_seconds"]), (300,314))

    def test_recommended_version_and_language_persist(self):
        lookup = self.store.sources._lookup
        def localized(cat, kind, ids, languages=()):
            raw = lookup(cat, kind, ids)
            for rows in raw.values():
                rows[-1]["language"] = "zh-TW"
            return raw
        self.store.sources._lookup = localized
        cfg = self.call("/templates", dict(template(), languages=[], min_seconds=None, max_seconds=None))
        view = self.call("/preview",dict(template_id=cfg["id"],version=1))
        self.assertEqual([r["language"] for r in view["items"]], ["zh-tw","zh-tw"])
        bid = self.call("/batches",dict(operation_id="t", token=view["token"],
                         items=[dict(key=view["items"][0]["key"],count=1)]))["id"]
        with self.store.db() as db:
            target = json.loads(db.execute("select target from targets where batch=?", (bid,)).fetchone()[0])
            self.assertEqual((target["language"],target["content_id"]), ("zh-tw","zA"))

    def test_paid_rank_never_swaps_for_a_different_language(self):
        def entries(cat, day, ranked_languages):
            ranked_languages.update(A="es",B="ja")
            return "today", {"A":["A"],"B":["B"]}, {"A":1,"B":2}
        lookup = self.store.sources._lookup
        def localized(cat, kind, ids):
            raw = lookup(cat,kind,ids)
            raw["B"].append(dict(raw["B"][0],language="ja"))
            return raw
        self.store.sources._lookup = localized
        with mock.patch.object(boards,"board",entries):
            cfg = self.call("/templates", dict(template("dramawave"), languages=[]))
            for scheduled in [False,True]:
                view = self.store.preview(self.actor,dict(template_id=cfg["id"], version=1),scheduled=scheduled)
                self.assertEqual([(r["language"],r["count"]) for r in view["items"]], [("ja",1)])


class Narration(TestCase):
    def test_voices_and_unicode_captions(self):
        from clip_batches.sources import LANGUAGE_NAMES
        from clip_batches.recap_voice import PROFILES, valid_line, units, voice_name
        self.assertEqual(set(LANGUAGE_NAMES),set(PROFILES))
        for lang in PROFILES:
            self.assertNotEqual(voice_name(lang,"male"),voice_name(lang,"female"))
        self.assertEqual(voice_name("es","female"),"es-ES-ElviraNeural")
        self.assertEqual(voice_name("ja","male"),"ja-JP-KeitaNeural")
        with self.assertRaises(recap.SmartError):
            voice_name("unknown","male")
        for lang, line in [("zh-tw","她終於知道，那封信藏著什麼秘密。"), ("ja","あの日、彼は玄関の前で何を見たのか？"),
                           ("th","เธอเปิดจดหมายลับที่พบอยู่ในห้อง"), ("ko","그녀는 진실을 알았다."),
                           ("ar","هل اكتشفت السر؟"), ("hi","उसने दरवाज़ा खोला।")]:
            self.assertTrue(valid_line(line,lang))
            self.assertFalse(valid_line("English words.",lang))
            text = line*3
            self.assertGreater(units(text,lang),2)
            words = [dict(start=0,end=1700,text=line),dict(start=1800,end=3500,text=line),
                     dict(start=3700,end=5400,text=line)]
            captions = recap.captions(text,words,0,5500,1,0,lang)
            self.assertEqual("".join(c["text"].replace(" ","") for c in captions),text.replace(" ",""))
            self.assertTrue(all(c["start"]<c["end"]<=5500 for c in captions))
            if lang in ("zh-tw","ja","th"):
                self.assertGreater(len(captions),1)

    def test_localized_speech_and_dialogue(self):
        from ai_video_editing import language_media
        data = [dict(text="こんにちは",start=50,end=1050)]
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(recap.speech,"executable",return_value="exe"), \
             mock.patch.object(recap.subprocess,"run",return_value=SimpleNamespace(stdout=json.dumps(data))) as run, \
             mock.patch.object(recap,"command",return_value=b"x"*48000):
            recap.voice("こんにちは。",0,30,Path(tmp),"ja","ja-JP-NanamiNeural")
            self.assertEqual(json.loads(run.call_args.kwargs["input"])["voice"],"ja-JP-NanamiNeural")
            with mock.patch.dict("os.environ",AI_VIDEO_EDITING_WHISPER_MODEL=__file__), \
                 mock.patch.object(language_media,"transcribe",return_value=dict(cues=data)) as transcribe:
                recap.spoken_lines("x",dict(sound=[30,60],line="対話"),tmp,8000,"ja")
                self.assertEqual(transcribe.call_args.args[1],"ja")

    def test_long_multilingual_cut_reaches_the_renderer(self):
        from ai_video_editing import composition
        import wave
        # Simulate scene analysis, script and speech. Exercise the actual timing, WAV store and renderer contract.
        actor = dict(user_id="creator")
        events = [dict(start=i*15000,end=(i+1)*15000,story="她決定親自送信。") for i in range(80)]
        group = [dict(source_id="a",series_code="s",episode=1,asset={})]
        narrator_calls, sections = [], []
        def model(prompt):
            self.assertIn("zh-TW",prompt)
            context = json.loads(prompt.split("Facts:\n")[1].split("\n")[0])
            self.assertEqual(context["narrator"], "female" if not context["first"] else None)
            if "Independently" in prompt:
                return {"lines":[]}
            sections.append(len(context["timeline"]))
            return dict(narrator="female", lines=[dict(id=v["id"],text="她"*v["target"]+"。") for v in context["timeline"]])
        def fake(text, at, frames, folder, language, narrator):
            narrator_calls.append((language,narrator))
            return b"\x00\x00"*(frames*800),[dict(start=recap.ms(at),end=recap.ms(at+frames),text=text)]
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(recap,"voice",side_effect=fake), \
             mock.patch.object(recap.story_scenes,"infer",side_effect=model):
            rt = runtime.Runtime(tmp)
            cfg = dict(voice_rate=1.15,min_seconds=1200,max_seconds=1200)
            unit, ref = recap.plan(rt,actor,group,dict(language="zh-tw",title="信"),cfg,{"1":dict(events=events)})
            self.assertEqual(ref["duration_ms"],1200000)
            self.assertEqual(set(narrator_calls),{("zh-tw","zh-TW-HsiaoChenNeural")})
            self.assertGreater(len(sections),1)
            with mock.patch.object(rt,"asset",return_value=dict(duration_ms=1200000)):
                normalized = rt.normalize([unit],actor)[0]["composition"]
            path,_ = composition.audio(rt,normalized["speech_id"],runtime.owner(actor))
            self.assertGreater(path.stat().st_size,32*1024**2)
            with wave.open(str(path),"rb") as track:
                self.assertEqual(track.getnframes(), 1200*24000)
            with self.assertRaises(runtime.Fault):
                composition.audio(rt,normalized["speech_id"],"stranger")
            self.assertEqual(normalized["cues"][-1]["end"],1200000)

    def test_open_ended_timeline_compacts_without_dropping_end(self):
        parts = [dict(id=i, frames=450, voice=[(dict(source_id="a",episode=1),i*660,(i+1)*660)], live=None)
                 for i in range(85)]
        lines = {i:"word "*57 for i in range(85)}
        frames = recap.fit_pace(parts,lines,dict(min_seconds=None,max_seconds=None,voice_rate=1.15),"en")
        self.assertGreater(frames,1200*30)
        self.assertGreater(len(recap.timeline(parts)),300)
        compact = recap.timeline(parts, compact=True)
        self.assertEqual(len(compact),85)
        self.assertEqual(sum(round(c["end_ms"]*.03)-round(c["start_ms"]*.03) for c in compact),frames)


class Timeline(TestCase):
    def test_chronology_audio_and_duration(self):
        events = [dict(a=i*450,b=(i+1)*450,episode=1,source_id="a",story="action",id=i+1,
                       sound=[i*450+320,i*450+420],line="Ok.") for i in range(50)]
        parts = recap.chapters(events,9300)
        def fake(text,at,frames,folder,language,narrator):
            return b"01"*(frames*800),[dict(start=recap.ms(at),end=recap.ms(at+frames),text=text)]
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(recap,"voice",side_effect=fake):
            clips,cues,_,frames=recap.assemble(parts,{p["id"]:"VO" for p in parts},Path(tmp),"en","test")
        self.assertEqual(frames,9300)
        self.assertTrue(any(not c["mute"] for c in clips))
        self.assertEqual(cues[-1]["end"],310000)
        self.assertTrue(all(a["end_ms"]<=b["start_ms"] for a,b in zip(clips,clips[1:])))
        self.assertEqual(sum(round(c["end_ms"]*.03)-round(c["start_ms"]*.03) for c in clips),9300)

    def test_measured_pace_and_dialogue(self):
        # A short final draft should not be stretched to fill the original budget.
        parts = [dict(id=i, frames=300, voice=[({},0,500)], live=({},500,620)) for i in range(22)]
        # Old batch snapshots retain their original rate.
        for rate, words, wpm in [(boards.VOICE_RATE, 37, 226.5), (1.30, 42, 256.1)]:
            lines = {i:"word "*words for i in range(22)}
            total = recap.fit_pace(parts,lines,dict(voice_rate=rate,min_seconds=300,max_seconds=320),"en")
            self.assertTrue(9000<=total<=9600)
            self.assertAlmostEqual(words*22*1800/(total-22*120),wpm,places=1)
            self.assertTrue(all(p["live"][1:]==(500,620) for p in parts))
        pauses,words=recap.tighten([dict(start=0,end=200),dict(start=950,end=1200)])
        self.assertEqual(pauses,[(340,835)])
        self.assertEqual(words[-1]["start"],455)

    def test_limits(self):
        with self.assertRaises(recap.SmartError):
            recap.chapters([dict(a=0,b=300)],9300)

    def test_rank_is_current_and_keeps_each_language(self):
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
                languages = {}
                ids = boards.board("dramawave",date(2026,12,31),ranked_languages=languages)[1]
                self.assertEqual(list(ids), ["1","2","100"])
                self.assertEqual(languages, {"1":"ja","2":"en","100":"en"})
                self.assertEqual(list(boards.board("dramawave",date(2026,12,31),["en"])[1]),["2","100"])
                with self.assertRaises(runtime.Fault):
                    boards.board("dramawave",date(2027,1,1))
