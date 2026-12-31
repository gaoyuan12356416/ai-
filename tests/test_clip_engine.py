"""Offline integration for the bridge: real editor SQLite, no provider or GPU."""

import hashlib
import json
import os
import sys
import tempfile
import unittest
from collections import Counter
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "features"))
from ai_video_editing import catalog, smart_media, smart_model, story_cut_review, story_scenes, studio
from clip_batches import engine
from clip_batches.processing import Coordinator, batch_dto, editor_actor
from clip_batches.store import Store

rtm = engine.runtime


class BatchEngineTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.rt = rtm.Runtime(Path(temp.name) / "editor")
        studio.setup(self.rt)
        self.login = dict(tenant_key="tenant", user_id="test", name="QA", admin=False)
        self.actor = editor_actor(self.login)
        self.who = rtm.owner(self.actor)
        self.e = engine.Engine(self.rt)
        self.target = dict(
            id="line-01",
            catalog="moboreels",
            key=catalog.source_key(["1001"]),
            content_id="1001",
            title="Example",
            language="en",
            count=3,
            episodes=[1, 2, 3],
        )
        self.cfg = dict(style="hook", min_seconds=12, max_seconds=50, mode="independent", variants=1)
        for p in (
            patch.object(
                engine.story,
                "boundaries",
                side_effect=lambda *args: dict(cuts=[], captions=[], quiet=[], cues=[], signatures=[]),
            ),
            patch.dict(os.environ, AI_VIDEO_EDITING_CODEX_BIN="", AI_VIDEO_EDITING_VISION_BASE_URL=""),
            patch.object(engine.story_long, "profile", return_value=None),
            patch.object(
                smart_model, "_model_json_once", side_effect=AssertionError("Unexpected inference")
            ),
        ):
            p.start()
            self.addCleanup(p.stop)

    def step(self, state=None, retry=False):
        return self.e.step(self.actor, self.cfg, self.target, state, retry=retry)

    def complete_imports(self, duration=20000, missing=None):
        with self.rt.db(True) as db:
            rows = db.execute("SELECT * FROM catalog_imports WHERE status IN ('queued','ns_queued')").fetchall()
            for row in rows:
                n = row["episode"]
                if n == missing:
                    db.execute(
                        "UPDATE catalog_imports SET status='failed',error='集不可用' WHERE id=?",
                        (row["id"],),
                    )
                    continue
                aid = f"aa_{n:032x}"
                meta = dict(duration_ms=duration, width=720, height=1280, has_audio=True)
                payload = f"source-{n}".encode()
                (self.rt.root / "uploads" / (aid + ".mp4")).write_bytes(payload)
                db.execute(
                    "INSERT INTO assets VALUES(?,?,?,?,?,?,?,?)",
                    (
                        aid,
                        self.who,
                        f"Source {n}",
                        "Test",
                        n,
                        hashlib.sha256(payload).hexdigest(),
                        rtm.packed(meta),
                        1,
                    ),
                )
                db.execute(
                    "UPDATE catalog_imports SET status='ready',asset_id=? WHERE id=?", (aid, row["id"])
                )

    def complete_analysis(self, signal=False):
        with self.rt.db(True) as db:
            jobs = db.execute("SELECT * FROM editor_source_jobs WHERE status='queued'").fetchall()
            for job in jobs:
                candidates = [
                    dict(
                        id=f"e{i}",
                        tag=tag,
                        engine="multimodal",
                        start_ms=t,
                        end_ms=t + 3100,
                        anchor_ms=t + 1400,
                        category=tag,
                        reason=f"Action {i}",
                        transcript=f"Line {i}",
                    )
                    for i, (t, tag) in enumerate(
                        [(600, "conflict"), (5000, "turn"), (10500, "emotion"), (16000, "cliffhanger")]
                    )
                ]
                result = dict(engine="signal" if signal else "multimodal", candidates=candidates)
                db.execute(
                    "UPDATE editor_source_jobs SET status='succeeded',result=? WHERE id=?",
                    (rtm.packed(result), job["id"]),
                )

    def advance(self, state=None, duration=20000, missing=None, signal=False):
        imported = self.step(state)
        if "导入" not in imported["stage"]:
            # The next full-series page may already be on disk.
            self.assertIn(self.cfg["style"],engine.FULL_SERIES)
            self.assertGreater(state["offset"],0)
            self.assertIn("分析",imported["stage"])
        self.complete_imports(duration, missing)
        analyzed = self.step(imported["state"])
        self.assertIn("分析", analyzed["stage"])
        self.complete_analysis(signal)
        planning = self.step(analyzed["state"])
        self.assertIn("选段", planning["stage"])
        return planning["state"]

    def dw_config(self, count, episodes, low, high):
        self.target.update(catalog="dramawave", key=catalog.source_key(["dw", "app", "US", "en"]),
                           episodes=list(range(1, episodes + 1)), count=count)
        self.cfg.update(style="dw_romance", min_seconds=low, max_seconds=high)

    @staticmethod
    def screen(rt, actor, src):
        ep = src["episode"]
        hook = None
        if ep in (5, 11, 23, 28, 36):
            hook = dict(start_ms=12000, end_ms=27500, score=5 if ep == 28 else 4, reason="拥吻被打断")
        return dict(body_ok=True, stamp=src["asset"]["sha256"], hook=hook)

    def test_continue_importing_before_opening_another_full_series(self):
        self.dw_config(1, 60, 600, 1800)
        self.cfg["style"] = "dw_highlight"
        first = self.step()
        with self.rt.db(True) as db:
            db.execute("UPDATE catalog_imports SET status='downloading',lease='live' WHERE episode=1")
            db.execute("UPDATE catalog_imports SET status='failed' WHERE episode=2")
        self.complete_imports(85000)
        state = self.step(first["state"])["state"]
        self.step(state)
        self.step(state)
        with self.rt.db() as db:
            rows = list(db.execute("SELECT episode,status,lease FROM catalog_imports ORDER BY episode"))
        self.assertEqual(list(range(1,25)), [r[0] for r in rows])
        self.assertEqual(("downloading","live"),tuple(rows[0])[1:])
        self.assertEqual("failed",rows[1][1])
        self.assertFalse(state["items"])
        self.assertEqual(0,state["offset"])

    def test_follow_up_uses_only_spare_owner_slots_and_honours_frozen_range(self):
        self.dw_config(1, 60, 600, 1800)
        self.step()
        target = dict(self.target, key=catalog.source_key(["dw2","app","US","en"]))
        engine.fill_import_slots(self.rt, self.actor, target, list(range(17,41)))
        engine.fill_import_slots(self.rt, self.actor, target, list(range(17,41)))
        other = dict(self.actor, user_id="another")
        engine.fill_import_slots(self.rt, other, target, [50,55])
        with self.rt.db() as db:
            rows = list(db.execute("SELECT owner,episode FROM catalog_imports WHERE source_key=? ORDER BY episode",
                                   (target["key"],)))
        self.assertEqual([i[1] for i in rows if i[0] == self.who],list(range(17,25)))
        self.assertEqual([i[1] for i in rows if i[0] == rtm.owner(other)],[50,55])

    def test_netshort_highlight_short_exact_and_unbounded(self):
        self.target.update(catalog="netshort", key=catalog.source_key(["1001","en_US","LA01"]),
                           count=1, episodes=[1])
        self.cfg.update(style="dw_highlight", catalog="netshort", min_seconds=12, max_seconds=12)
        state = self.advance(duration=80000)
        def screen(rt, actor, src, key, prompt, chooser):
            self.assertEqual(key,"netshort_highlight")
            return dict(body_ok=True,stamp=src["asset"]["sha256"],
                        hooks=[dict(start_ms=10000,end_ms=14000,score=95,reason="对峙")])
        with patch.object(engine.dw_romance, "inspect_episode", side_effect=screen):
            state = self.step(state)["state"]
            out,=self.step(state)["outputs"]
        self.assertEqual((out["duration_ms"],out["opening_ms"]),(12000,4000))
        sources=[dict(duration_ms=2400000,candidates=[],episode=1)]
        screens={"1":dict(stamp="v",hooks=[dict(start_ms=2100000,end_ms=2104000,score=94)])}
        spans=[dict(start_ms=0,end_ms=2400000,episode=1,source_id="a")]
        for low, high in [(None,None),(2200,None),(None,2404),(2404,2404)]:
            opts=engine.dw_highlight.windows(sources,spans,screens,dict(self.cfg,min_seconds=low,max_seconds=high),72120)
            result=next(opts)
            self.assertEqual((result[3],result[4]),(0,72000))

    def test_two_netshort_flashbacks_use_separate_continuous_stories(self):
        self.target.update(catalog="netshort", key=catalog.source_key(["1001","en_US","LA01"]),
                           count=2, episodes=list(range(1,9)))
        self.cfg.update(style="long", catalog="netshort", highlight_opening=True,
                        min_seconds=300, max_seconds=1200)
        state = self.advance(duration=80000)

        def screen(rt, actor, src, key, prompt, chooser):
            self.assertEqual(key,"netshort_highlight")
            self.assertIn("NetShort", prompt)
            hook = dict(start_ms=36000,end_ms=40000,score=95,reason="对峙")
            return dict(body_ok=True, stamp=src["asset"]["sha256"],
                        hooks=[hook] if src["episode"] in (3,7) else [])

        with patch.dict(os.environ,CLIP_SCREEN_WORKERS="8"), patch.object(
                engine.dw_romance, "inspect_episode", side_effect=screen):
            state = self.step(state)["state"]
            outputs = self.step(state)["outputs"]
            self.assertEqual(outputs,self.step(state)["outputs"])
        self.assertEqual(len({o["opening_hash"] for o in outputs}),2)
        self.assertEqual([o["duration_ms"] for o in outputs],[324000,324000])
        self.assertEqual(sorted([[s[0] for s in o["body_frames"]] for o in outputs]),
                         [[1,2,3,4],[5,6,7,8]])

    def test_highlight_searches_all_pages_and_replays_exact_outputs(self):
        self.dw_config(3, 32, 600, 1800)
        self.cfg["style"] = "dw_highlight"
        state = None

        def screen(rt, actor, src):
            ep = src["episode"]
            hooks = []
            if ep in (4, 8, 15, 18, 26, 30):
                hooks.append(dict(start_ms=45000, end_ms=49000, score=100 if ep == 30 else 82, reason="证据曝光"))
            return dict(body_ok=ep != 15, stamp=src["asset"]["sha256"], hooks=hooks)

        with patch.object(engine.dw_highlight, "screen", side_effect=screen) as scan:
            for size in (12, 12, 8):
                state = self.advance(state, duration=80067)
                for _ in range(size):
                    step = self.step(state)
                    state = step["state"]
                    self.assertEqual([], step["outputs"])
                    self.assertIn("剧情高光", step["stage"])
                before = state
                step = self.step(state)
                state = step["state"]
                if state["offset"] < 32:
                    self.assertEqual([], step["outputs"])
            self.assertEqual(32, scan.call_count)
            self.assertEqual(step["outputs"], self.step(before)["outputs"])
        self.assertEqual(3, len(step["outputs"]))
        self.assertEqual(3, len({v["opening_hash"] for v in step["outputs"]}))
        with self.rt.db() as db:
            units = [json.loads(r[0]) for r in db.execute("SELECT unit_data FROM tasks")]
            self.assertEqual(3, len(units))
            self.assertEqual(0, db.execute("SELECT COUNT(*) FROM ai_editor_material_intake").fetchone()[0])
        self.assertEqual(f"aa_{30:032x}", units[0]["clips"][0]["source_id"])
        for u in units:
            first, *body = u["clips"]
            self.assertEqual(4000, engine.story_long.output_ms([first]))
            self.assertEqual(4000, u["composition"]["cues"][0]["start"])
            self.assertTrue(600000 <= engine.story_long.output_ms(u["clips"]) <= 1800000)
            self.assertTrue(any(c["source_id"] == first["source_id"] and c["start_ms"] <= first["start_ms"]
                                and c["end_ms"] >= first["end_ms"] for c in body))
            eps = [int(c["source_id"][3:], 16) for c in body]
            self.assertNotIn(15, eps)
            self.assertEqual(list(range(eps[0], eps[-1] + 1)), eps)
        for i, v in enumerate(step["outputs"]):
            for earlier in step["outputs"][:i]:
                self.assertLess(engine.dw_romance.overlap(v["body_frames"], earlier["body_frames"]), 0.80)

    def test_parallel_screen_keeps_checkpoints_and_all_episodes(self):
        self.dw_config(1, 14, 600, 1800)
        self.cfg["style"] = "dw_highlight"
        state = self.advance(duration=80067)
        def screen(rt, actor, src):
            return dict(body_ok=True, stamp=src["asset"]["sha256"], hooks=[])
        with patch.dict("os.environ", CLIP_SCREEN_WORKERS="4"), patch.object(
                engine.dw_highlight, "screen", side_effect=screen) as scan:
            for i in range(3):
                step = self.step(state)
                state = step["state"]
                self.assertEqual((i + 1)*4, len(state["screens"]))
                self.assertFalse(step["outputs"])
                self.assertFalse(step["done"])
            self.assertEqual(12, scan.call_count)
            self.assertEqual(12, self.step(state)["state"]["offset"])

    def test_highlight_screen_rejects_weak_events_and_mid_sentence_cuts(self):
        self.dw_config(2, 1, 600, 600)
        self.cfg["style"] = "dw_highlight"
        state = self.advance(duration=631033)
        asset = self.rt.asset(state["jobs"]["1"]["asset_id"], self.actor)
        row = dict(first=55, last=55, score=98, reason="当场揭穿")
        invalid = [dict(row, score=79), dict(row, first=0), dict(row, last=111)]
        self.assertEqual([], engine.dw_highlight.highlights(self.rt, self.actor, asset, invalid, 96, 6600)["hooks"])
        edges = dict(cuts=[], captions=[], quiet=[], cues=[dict(start=350000, end=372000)])
        with patch.object(engine.dw_highlight.story_edges, "boundaries", return_value=edges):
            self.assertEqual([], engine.dw_highlight.highlights(self.rt, self.actor, asset, [row], 96, 6600)["hooks"])
        edges.update(cues=[], cuts=[356700, 359700])
        with patch.object(story_scenes, "sheet_files", return_value=["frames"]), patch.object(
            story_scenes, "infer", return_value=dict(body_ok=True, openings=[row])
        ) as infer, patch.object(engine.dw_highlight.story_edges, "boundaries", return_value=edges):
            step = self.step(state)
            self.step(state)
            self.assertEqual(1, infer.call_count)
            result = self.step(step["state"])
        self.assertEqual(1, len(result["outputs"]))
        self.assertEqual(600000, result["outputs"][0]["duration_ms"])
        self.assertTrue(3000 <= result["outputs"][0]["opening_ms"] <= 5000)
        self.assertIn("缺 1 条", result["error"])

    def test_dw_waits_for_paid_episodes_and_cuts_five_distinct_stories(self):
        self.dw_config(5, 46, 600, 1800)
        state = None
        with patch.object(engine.dw_romance, "screen", side_effect=self.screen) as scan:
            for _ in range(4):
                state = self.advance(state, duration=85000)
                for _ in range(13):
                    before = state
                    result = self.step(state)
                    state = result["state"]
                    if result["outputs"] or state["offset"] > before["offset"]:
                        break
                if state["offset"] < 46:
                    self.assertEqual([], result["outputs"])
            self.assertEqual(46, scan.call_count)
            self.assertEqual(5, len(result["outputs"]))
            self.assertEqual(5, len({v["opening_hash"] for v in result["outputs"]}))
            self.assertEqual(result["outputs"], self.step(before)["outputs"])
        with self.rt.db() as db:
            units = [json.loads(r[0]) for r in db.execute("SELECT unit_data FROM tasks")]
            self.assertEqual(5, len(units))
            self.assertEqual(0, db.execute("SELECT COUNT(*) FROM ai_editor_material_intake").fetchone()[0])
            self.assertEqual(f"aa_{28:032x}", units[0]["clips"][0]["source_id"])
            for u in units:
                clips = u["clips"]
                body = [int(c["source_id"][3:], 16) for c in clips[1:]]
                self.assertEqual(list(range(body[0], body[-1] + 1)), body)
                self.assertIn(int(clips[0]["source_id"][3:], 16), body)
                self.assertTrue(600000 <= engine.story_long.output_ms(clips) <= 1800000)
                self.assertEqual(["EARLIER", "WATCH THE FULL STORY"], [c["text"] for c in u["composition"]["cues"]])
                self.assertEqual(15500, u["composition"]["cues"][0]["start"])

    def test_dw_no_unsafe_episodes_or_filler_and_frame_exact_duration(self):
        self.dw_config(3, 12, 600, 600)
        state = self.advance(duration=127033)
        def screen(*args):
            return dict(self.screen(*args), body_ok=args[-1]["episode"] != 5)
        with patch.object(engine.dw_romance, "screen", side_effect=screen):
            for _ in range(13):
                result = self.step(state)
                state = result["state"]
        self.assertIn("缺 2 条", result["error"])
        self.assertEqual([600000], [o["duration_ms"] for o in result["outputs"]])
        self.assertTrue(all(ep > 5 for ep, a, b in result["outputs"][0]["body_frames"]))

    def test_dw_screen_requires_positive_evidence_and_caches_by_owner(self):
        self.dw_config(1, 1, 60, 120)
        state = self.advance(duration=80000)
        asset = self.rt.asset(state["jobs"]["1"]["asset_id"], self.actor)
        row = dict(approved=True, first=10, peak=12, last=26, adults=True, consent_ok=True, covered=True,
                   beat="interrupted", score=4, reason="双方拉近彼此被打断")
        for invalid in [dict(adults=False), dict(consent_ok=None), dict(covered=1), dict(first=-1),
                        dict(covered=False), dict(last=99), dict(score=3), dict(peak=30),
                        dict(beat="sweet"), dict(approved=False), dict(peak=None)]:
            self.assertIsNone(engine.dw_romance.opening(self.rt, self.actor, asset, dict(row, **invalid), 80, 1000))
        with patch.object(story_scenes, "sheet_files", return_value=["frames"]), patch.object(
            story_scenes, "infer", side_effect=[dict(body_ok=True, openings=[row]), row]
        ) as infer, patch.object(engine.dw_romance.story_edges, "boundaries",
                return_value=dict(cuts=[], captions=[], quiet=[], cues=[], signatures=[])):
            first = self.step(state)
            again = self.step(state)
            self.assertEqual(2, infer.call_count)  # Full scan and one cached local review.
            self.assertEqual(first["state"]["screens"], again["state"]["screens"])
            result = first["state"]["screens"]["1"]
            self.assertEqual(4, result["hook"]["score"])
            self.assertEqual([result["hook"]], result["hooks"])

    def test_render_replay_ranges_retry_and_owner(self):
        self.target.update(episodes=[2, 3, 4])
        previous = self.advance()
        out = self.step(previous)
        self.assertEqual(3, len(out["outputs"]))
        self.assertEqual(3, len({r["script"] for r in out["outputs"]}))
        # Crash after the editor committed the task IDs but before our checkpoint.
        replay = self.step(previous)
        self.assertEqual(replay["outputs"], out["outputs"])
        with self.rt.db(True) as db:
            imports = db.execute("SELECT episode FROM catalog_imports ORDER BY episode").fetchall()
            self.assertEqual([2, 3, 4], [r[0] for r in imports])
            self.assertEqual(0, db.execute("SELECT count(*) FROM ai_editor_material_intake").fetchone()[0])
            tasks = db.execute("SELECT * FROM tasks").fetchall()
            self.assertEqual(3, len(tasks))
            for task in tasks:
                clips = json.loads(task["unit_data"])["clips"]
                self.assertTrue(all(c["source_id"] in {f"aa_{i:032x}" for i in (2, 3, 4)} for c in clips))
                self.assertTrue(12000 <= engine.story_long.output_ms(clips) <= 50000)
            db.execute("UPDATE tasks SET status='completed'")
            db.execute("UPDATE tasks SET status='failed',error='GPU' WHERE id=?", (tasks[0]["id"],))
        done = self.step(out["state"])
        self.assertTrue(done["done"])
        self.assertIn("渲染失败", done["error"])
        self.assertEqual(2, sum(bool(row["url"]) for row in done["outputs"]))
        again = self.step(done["state"], retry=True)
        self.assertFalse(again["done"])
        self.assertEqual(Counter(ready=2, running=1), Counter(r["status"] for r in again["outputs"]))
        with self.rt.db(True) as db:
            db.execute("UPDATE tasks SET status='completed'")
        complete = self.step(again["state"])
        self.assertTrue(complete["done"])
        self.assertEqual(100, complete["progress"])
        self.assertTrue(
            all(
                x["download_url"] == "/api/clip-batches/media/" + x["task_id"] + "?download=1"
                for x in complete["outputs"]
            )
        )
        self.actor["user_id"] = "other"
        with self.assertRaises(rtm.Fault):
            self.step(previous)

    def test_mixed_and_variant_distribution(self):
        self.cfg.update(mode="mixed", variants=5)
        self.target["count"] = 11
        previous = self.advance()
        mixed = self.step(previous)
        self.assertEqual([3, 4, 4], sorted(Counter(r["script"] for r in mixed["outputs"]).values()))
        self.target["id"] = "line-02"
        self.cfg["mode"] = "variant"
        # Another batch may reuse content-addressed analysis but never order IDs.
        result = self.step()
        self.assertIn("选段", result["stage"])
        variant = self.step(result["state"])
        self.assertEqual([1, 5, 5], sorted(Counter(r["script"] for r in variant["outputs"]).values()))
        with self.rt.db() as db:
            self.assertEqual(22, db.execute("SELECT count(*) FROM tasks").fetchone()[0])

    def test_paging_and_gap_do_not_render_duplicate_versions(self):
        self.target.update(count=30, episodes=list(range(1, 23)))
        self.cfg.update(min_seconds=10000, max_seconds=11000)
        state = None
        for _ in range(4):
            previous = self.advance(state)
            result = self.step(previous)
            state = result["state"]
        self.assertTrue(result["done"])
        self.assertIn("缺 30", result["error"])
        self.assertEqual(22, len(state["jobs"]))
        self.assertEqual([], result["outputs"])

    def test_thirty_unique_scripts_and_recover_without_checkpoint(self):
        self.target.update(count=30, episodes=list(range(1, 13)))
        self.cfg.update(min_seconds=60, max_seconds=180)
        original = self.step(self.advance())
        self.assertTrue(0 < len(original["outputs"]) < 30)
        replay = self.step()
        self.assertEqual(replay["outputs"], original["outputs"])
        final = self.step(self.advance(replay["state"]))
        self.assertEqual(30, len({item["script"] for item in final["outputs"]}))
        self.assertEqual(30, len(final["outputs"]))
        self.target["count"] = 40
        with self.assertRaisesRegex(rtm.Fault, "不同配置"):
            self.step()

    def test_long_story_spans_more_than_twenty_episodes(self):
        self.target.update(count=1, episodes=list(range(1, 31)))
        self.cfg.update(style="long", min_seconds=600, max_seconds=1200)
        state = None
        for i in range(3):
            result = self.step(self.advance(state))
            state = result["state"]
        self.assertEqual(1, len(result["outputs"]))
        self.assertEqual(600000, result["outputs"][0]["duration_ms"])
        self.assertIn("30集", result["outputs"][0]["segments"])

    def test_one_source_failure_keeps_good_render_and_retry_is_local(self):
        self.target.update(count=3, episodes=[1, 2, 3])
        self.cfg.update(style="long", min_seconds=600, max_seconds=1200)
        previous = self.advance(duration=610000, missing=2)
        out = self.step(previous)
        self.assertEqual(2, len(out["outputs"]))
        self.assertIn("缺 1", out["error"])
        with self.rt.db(True) as db:
            db.execute("UPDATE tasks SET status='completed'")
        done = self.step(out["state"])
        self.assertTrue(done["done"])
        retry = self.step(done["state"], retry=True)
        self.complete_imports(610000)
        analyzing = self.step(retry["state"])
        self.complete_analysis()
        selecting = self.step(analyzing["state"])
        result = self.step(selecting["state"])
        self.assertEqual(3, len(result["outputs"]))
        self.assertEqual(result["outputs"][:2], done["outputs"])
        self.assertEqual(3, len({item["script"] for item in result["outputs"]}))

    def test_degraded_vision_does_not_count_as_ai(self):
        previous = self.advance(signal=True)
        result = self.step(previous)
        self.assertTrue(result["done"])
        self.assertIn("暂无 AI", result["error"])
        self.assertEqual([], result["outputs"])

    def test_fingerprint_ignores_split_zoom_and_asset_id(self):
        a = [dict(source_id="A", start_ms=0, end_ms=6000)]
        b = [
            dict(source_id="B", start_ms=0, end_ms=3000, zoom_percent=110),
            dict(source_id="B", start_ms=3000, end_ms=6000, zoom_percent=110),
        ]
        hashes = dict(A="same", B="same")
        self.assertEqual(engine._fingerprint(a, hashes), engine._fingerprint(b, hashes))

    def test_long_scene_route_for_a_shorter_alternative(self):
        self.target.update(count=2, episodes=[1, 2])
        self.cfg.update(style="long", min_seconds=600, max_seconds=900)
        state = self.advance(duration=400000)

        def inference(prompt, images, *args):
            if images:
                return {"scenes": [dict(first=1, last=8, action="A"), dict(first=9, last=64, action="B")]}
            return {
                "routes": [
                    dict(
                        kind="primary",
                        story="A",
                        question="?",
                        ids=["1.1", "1.2", "2.1", "2.2"],
                        links=["a", "b", "c"],
                    ),
                    dict(
                        kind="opening", story="B", question="?", ids=["1.2", "2.1", "2.2"], links=["a", "b"]
                    ),
                ]
            }

        with patch.dict(os.environ, AI_VIDEO_EDITING_CODEX_BIN="offline"), patch.object(
            story_scenes, "command", return_value=b"fixture"
        ), patch.object(smart_model, "_model_json_once", side_effect=inference) as requests:
            result = self.step(state)
            self.assertEqual(3, requests.call_count)  # two scene maps, one route proposal
            self.assertEqual(2, len({out["script"] for out in result["outputs"]}))
            self.assertLess(result["outputs"][1]["duration_ms"], 800000)

    def test_review_path(self):
        self.integration("review")

    def test_automatic_path(self):
        self.integration("auto")

    def integration(self, intake):
        # Only model transport, decoded pixels, GPU completion, catalog responses
        # and remote delivery are synthetic. Reuse real claims, analysis, planner,
        # script/variant receipts, coordinator and custom-material state machine.
        cat = SimpleNamespace(mobo_scope="fixture", query=lambda _: [dict(lang_id=3, title="Test")])
        sources = SimpleNamespace(
            cat=cat,
            product=lambda a, pid: dict(id=pid, name="MoboReels"),
            verify_range=lambda c, t: t["episodes"],
            preview=lambda *_, **kwargs: [dict(self.target, key="alias", source_key=self.target["key"], error="")],
        )
        store = Store(self.rt.root / "test.sqlite", sources)
        io = Mock()
        io.request.side_effect = lambda item, drama, actor: dict(
            app_id=drama["product_id"], tenant=actor["tenant_key"], category="test", url="fixture"
        )
        io.formal.side_effect = lambda it: (
            ("100" + it["receipt_id"], it["receipt_id"], "") if it["receipt_id"] else ("", "", "")
        )
        io.submit.side_effect = [("accepted", str(i), "") for i in range(1, 4)]
        coordinator = Coordinator(store, self.rt, io)
        config = store.save(
            self.login,
            dict(
                self.cfg,
                enabled=True,
                name="Demo",
                catalog="moboreels",
                languages=["en"],
                free_only=True,
                distribution="total",
                product_id=3360,
                intake=intake,
            ),
        )
        pre = store.preview(
            self.login,
            dict(template_id=config["id"], version=1, kind="drama", rows=[dict(id="1001", count=3)]),
        )
        data = dict(token=pre["token"], operation_id="dry-submit", items=[dict(key="alias", count=3)])
        batch = store.create(self.login, data)
        self.assertEqual(store.create(self.login, data), batch)
        # Simulate a pre-upgrade batch and its paired template. The latter
        # upgrades on restart, but a running job must keep the original planner.
        legacy=dict(config,style="hook")
        legacy.pop("default_count",None)
        with store.db(True) as db:
            db.execute("UPDATE batches SET config=?", (rtm.packed(legacy),))
            db.execute("UPDATE templates SET config=?", (rtm.packed(legacy),))
        Store(store.path,sources)
        self.assertEqual(store.templates(self.login)[0]["style"],"dw_highlight")

        def tick():
            with store.db(True) as db:
                db.execute("UPDATE targets SET next_at=0")
            self.assertTrue(coordinator.step())
            with store.db() as db:
                self.assertEqual("", db.execute("SELECT error FROM targets").fetchone()[0])
                return batch_dto(db, db.execute("SELECT * FROM batches").fetchone())

        def decode(*_):
            points = [dict(frame=i, time=i * 500, db=-30.0, delta=0.1, luma=120) for i in range(40)]
            return bytes(smart_media.FRAME_BYTES * len(points)), points, 500

        calls = Counter()

        def inference(prompt, images, folder, base, binary, model, timeout):
            self.assertEqual((binary, model), ("offline", "fixture-model"))
            if not images:
                calls["outline"] += 1
                return dict(
                    question="Why?",
                    hooks=["1.1"],
                    endings=["3.5"],
                    beats=[
                        dict(id=f"{i}.{j}", role="turn", importance=3)
                        for i in range(1, 4)
                        for j in range(1, 6)
                    ],
                )
            if "candidates" in prompt:
                calls["analysis"] += 1
                return dict(
                    candidates=[
                        dict(id=f"ev{i:02}", tag="turn", score=0.9, reason=f"Action {i}")
                        for i in range(1, 6)
                    ]
                )
            calls["edges"] += 1
            return dict(windows=[dict(id=str(i), after_line=0, first_answer=0) for i in range(1, 6)])

        with patch.dict(
            os.environ, AI_VIDEO_EDITING_CODEX_BIN="offline", AI_VIDEO_EDITING_VISION_MODEL="fixture-model"
        ), patch.object(smart_media, "decode", side_effect=decode), patch.object(
            smart_media, "command", return_value=b"fixture"
        ), patch.object(
            story_cut_review, "command", return_value=b"fixture"
        ), patch.object(
            smart_model, "_model_json_once", side_effect=inference
        ):
            tick()
            self.complete_imports()
            tick()
            for _ in range(3):
                self.assertTrue(engine.source_jobs.execute_one(self.rt))
            tick()
            active = tick()
            self.assertEqual(Counter(analysis=3, outline=1, edges=3), calls)
            self.assertEqual((0, 3), (active["finished"], active["total"]))
        with self.rt.db(True) as db:
            self.assertEqual(3, db.execute("SELECT count(*) FROM tasks").fetchone()[0])
            self.assertEqual(0, db.execute("SELECT count(*) FROM ai_editor_material_intake").fetchone()[0])
            meta = dict(width=720, height=1280, sha256="a" * 64, duration_ms=34000, _cos=dict(size=12))
            db.execute("UPDATE tasks SET status='completed',meta=?", (rtm.packed(meta),))
        result = tick()
        self.assertEqual((3, 3), (result["finished"], result["scripts"]))
        tids = [v["id"] for v in result["targets"][0]["outputs"]]
        self.assertEqual(self.login, store.media(self.login, tids[0]))
        if intake == "review":
            self.assertFalse(coordinator.prepare())
            self.assertEqual(3, store.change(self.login, batch["id"], "approve", dict(ids=tids))["count"])
        else:
            self.assertEqual(3, result["pending_intake"])
        for _ in range(3):
            self.assertTrue(coordinator.prepare())
            self.assertTrue(coordinator.workflow.tick())
        self.assertFalse(coordinator.prepare())
        self.assertFalse(coordinator.workflow.tick())
        for call in io.submit.call_args_list:
            req = call.args[0]
            self.assertEqual((3360, "tenant", "fine cut"), (req["app_id"], req["tenant"], req["category"]))
        with store.db() as db:
            final = batch_dto(db, db.execute("SELECT * FROM batches").fetchone())
            self.assertEqual(("ready", 3), (final["status"], final["stored"]))


if __name__ == "__main__":
    unittest.main()
