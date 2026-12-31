"""Regression tests for the adult, non-nude DramaWave cold-open selection."""

import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "features"))
from clip_batches import dw_romance as dw, engine
from ai_video_editing.smart_common import SmartError


class RomanceTest(unittest.TestCase):
    def setUp(self):
        self.src = [
            dict(episode=n, asset=dict(sha256=f"h{n}"), source_id=str(n), duration_ms=100000,
                 candidates=[], series_code="en", title=str(n)) for n in range(1, 21)
        ]
        self.cfg = dict(min_seconds=600, max_seconds=1800, mode="independent", style=dw.STYLE)
        self.screens = {str(n): dict(hooks=[], stamp=f"h{n}", body_ok=True) for n in range(1, 21)}
        self.row = dict(first=3, peak=4, last=20, adults=True, consent_ok=True, covered=True,
                        approved=True, score=5, beat="escalation", reason="成年双方拉近彼此的距离")
        self.asset = dict(duration_ms=100000)

        def continuous(_rt, _actor, group):
            return [dict(episode=s["episode"], source_id=s["source_id"],
                         start_ms=0, end_ms=s["duration_ms"]) for s in group], []
        p = patch.object(dw.story_long, "continuous", side_effect=continuous)
        p.start()
        self.addCleanup(p.stop)

    def add(self, ep, start=50000, score=5, beat="escalation"):
        self.screens[str(ep)]["hooks"].append(dict(start_ms=start, end_ms=start + 5000, score=score,
                                                   beat=beat, reason=beat, reviewed=True))

    def plan(self, count=3, items=None, language="en"):
        return engine._plan(None, None, self.src, dict(count=count, title="A", language=language),
                            self.cfg, dict(screens=self.screens, items=items or []))

    def test_only_an_explicit_non_nude_adult_clearance_can_nominate_or_open(self):
        src = dict(self.src[0], candidates=[dict(reason="亲吻", anchor_ms=41000, engine="multimodal")])
        for flags in (dict(adults=None), dict(adults=False), dict(adults=1), dict(covered=False), dict(consent_ok=None)):
            row = dict(self.row, **flags)
            self.assertFalse(list(dw.seeds(src, dict(body_ok=False, openings=[row]), 1000)))
            self.assertIsNone(dw.opening(None, None, self.asset, row, 30, 300))
        for flags in (dict(approved=False), dict(beat="ceremony"), dict(score=3), dict(peak=1000)):
            self.assertIsNone(dw.opening(None, None, self.asset, dict(self.row, **flags), 30, 300))
        self.assertEqual([(2000, 20000)], list(dw.seeds(src, dict(body_ok=False, openings=[self.row]), 1000)))
        # A generic description only prompts inspection. It does not approve a clip.
        self.assertTrue(list(dw.seeds(src, dict(body_ok=True, openings=[]), 1000)))

    def test_smiles_and_ceremonial_kisses_cannot_be_promoted_by_scores(self):
        for reason in ("男子托起她的下巴，女子微笑着靠近他，手始终贴在男子胸前。", "婚礼上双方接吻，宾客起哄。"):
            self.assertIsNone(dw.opening(None, None, self.asset, dict(self.row, reason=reason), 60, 300))
        nominated = [dict(self.row, first=1, peak=2, last=4), dict(self.row, first=10, peak=12, last=16)]
        ranges = list(dw.seeds(self.src[0], dict(body_ok=True, openings=nominated), 1000))
        self.assertIn((9000, 16000), ranges)
        self.assertEqual(2, len(ranges))

    def test_denser_review_cannot_expand_or_lose_the_peak(self):
        with patch.object(dw.story_edges, "boundaries", return_value={}), patch.object(
                dw.story_edges, "snap", return_value=(0, 99999, [])):
            h = dw.opening(None, None, self.asset, dict(self.row, peak=14), 64, 300, 30000)
        self.assertEqual((32100, 35700), (h["start_ms"], h["end_ms"]))
        self.assertLessEqual(h["peak_ms"] - h["start_ms"], 2000)

    def test_overlapping_windows_keep_the_stronger_action_and_localize_failure(self):
        high = dict(start_ms=12000, end_ms=16800, peak_ms=12400, score=5, beat="escalation", reviewed=True)
        weak = dict(high, score=4, start_ms=10500)
        separate = dict(high, start_ms=22400, end_ms=28300, peak_ms=23600)
        with patch.object(dw, "seeds", return_value=[(0, 1)] * 4), patch.object(
                dw, "review_scene", side_effect=[weak, SmartError("timeout", "", 503), high, separate]
        ), self.assertLogs(dw.LOG, level="WARNING"):
            result = dw.romance_hooks(None, None, self.src[0], dict(body_ok=False), 1000, None)
        self.assertEqual([separate, high], result["hooks"])
        self.assertEqual(1, result["review_failed"])
        self.assertIsNone(result["hook"])

    def test_motion_beats_inflated_kiss_scores_and_episode_diversity(self):
        self.add(18, 10000, score=4)
        self.add(18, 50000, score=4)
        self.add(19, 24000, score=5, beat="interrupted")
        self.screens["18"]["hooks"][0]["reason"] = "男方将她抱起放到桌沿，她环住他的肩。"
        self.screens["18"]["hooks"][1]["reason"] = "她攥住对方衣领主动拉近，他回应。"
        self.screens["19"]["hooks"][0].update(reason="两人捧脸拥吻被撞见，旁人惊呼。", movement="shift")
        plans = self.plan()
        self.assertEqual([(18, 10000), (18, 50000), (19, 24000)],
                         [(int(u["clips"][0]["source_id"]), u["clips"][0]["start_ms"]) for u, _ in plans])

    def test_scheduled_no_kiss_fallback_and_ref_for_review(self):
        self.cfg.update(recut=dict(source="romance_catalog"), min_seconds=60, max_seconds=130)
        self.add(3, 24000)
        self.screens["3"]["hooks"][0].update(movement="shift",reason="两人捧脸接吻，没有换位。")
        self.assertFalse(self.plan(1))
        self.add(6, 40000)
        self.screens["6"]["hooks"][0].update(reason="男方将她抱起放到桌沿，她环住他的肩。")
        (unit, ref), = self.plan(1)
        self.assertEqual(("6", "shift"), (unit["clips"][0]["source_id"], ref["action"]))
        self.assertGreaterEqual(ref["opening_ms"],2400)

    def test_reviewer_cannot_promote_a_kiss_with_a_label_or_a_negative(self):
        row = dict(self.row, movement="shift", reason="捧脸持续热吻，没有抱起或换位。")
        with patch.object(dw.story_edges, "boundaries", return_value={}), patch.object(
                dw.story_edges, "snap", return_value=(0, 99999, [])):
            hook = dw.opening(None, None, self.asset, row, 64, 300)
            self.assertEqual(("kiss", 4), (hook["movement"], hook["score"]))
            d = dict(row, reason="女子主动环住男子肩颈，男子抱着她向室内走去。")
            self.assertEqual("shift", dw.opening(None, None, self.asset, d, 64, 300)["movement"])
            self.assertIsNone(dw.opening(None, None, self.asset, dict(d, consent_ok=False), 64, 300))
        self.assertEqual("draw", dw.movement(dict(reason="两人换了角度，他转向颈侧亲吻。")))
        self.assertEqual("kiss", dw.movement(dict(reason="女子手搭在肩颈，两人持续拥吻。")))

    def test_smile_after_an_active_pull_is_not_a_smile_only_scene(self):
        row = dict(self.row, movement="draw", reason="女子握住男子的领带向自己方向牵拉，男子随她迈步，抬眼对她微笑。")
        with patch.object(dw.story_edges, "boundaries", return_value={}), patch.object(
                dw.story_edges, "snap", return_value=(0, 99999, [])):
            self.assertEqual("draw", dw.opening(None, None, self.asset, row, 64, 300)["movement"])
            still = dict(row, reason="她碰了碰他的领带，他微笑着看她。")
            self.assertIsNone(dw.opening(None, None, self.asset, still, 64, 300))

    def test_early_reciprocal_action_can_lead_the_next_cleared_episode(self):
        self.cfg.update(min_seconds=60, max_seconds=145)
        self.src = self.src[:3]
        self.add(1, 4800, score=4)
        early = self.screens["1"]["hooks"][0]
        early.update(movement="draw", reason="她抓住他衬衫衣襟并向两侧拉开，他搂住她的腰并低头靠近。")
        self.assertEqual("draw", dw.movement(early))
        self.add(2, 30000, score=5, beat="sustained")
        unit, ref = self.plan(count=1)[0]
        self.assertEqual("1", unit["clips"][0]["source_id"])
        self.assertEqual("LATER", unit["composition"]["cues"][0]["text"])
        self.assertEqual([2, 0], ref["body_frames"][0][:2])
        self.screens["2"]["hooks"].clear()
        early["reviewed"] = False
        self.assertEqual([], self.plan())
        early["reviewed"] = True
        self.screens["2"]["body_ok"] = False
        self.assertEqual([], self.plan())
        self.src.pop(1)
        self.assertEqual([], self.plan())

    def test_close_events_make_three_distinct_stories_and_legacy_stamp_stays_used(self):
        self.add(19, 40000)
        self.add(19, 65000, beat="interrupted")
        self.add(20, 30000, beat="sustained")
        self.screens["20"]["body_ok"] = False
        planned = self.plan()
        self.assertEqual(3, len(planned))
        self.assertEqual(3, len({r["opening_hash"] for _, r in planned}))
        for i, (unit, r) in enumerate(planned):
            self.assertTrue(600000 <= r["duration_ms"] <= 1800000)
            body = r["body_frames"]
            self.assertNotIn(20, [ep for ep, _, _ in body])
            self.assertEqual(list(range(body[0][0], body[-1][0] + 1)), [ep for ep, _, _ in body])
            self.assertTrue(all(dw.overlap(body, prev["body_frames"]) < .80 for _, prev in planned[:i]))
        self.assertEqual("19", planned[0][0]["clips"][0]["source_id"])
        old = dict(planned[0][1], opening_hash="h19")
        self.assertTrue(all(u["clips"][0]["source_id"] != "19" for u, _ in self.plan(items=[old])))

    def test_rejected_episode_never_enters_body_and_card_reflects_direction(self):
        self.cfg.update(max_seconds=600)
        self.screens["1"]["body_ok"] = False
        self.add(1, 57000)
        self.add(10, 8000, score=4)
        unit, ref = self.plan(count=1, language="ja")[0]
        self.assertEqual("1", unit["clips"][0]["source_id"])
        self.assertEqual("その後", unit["composition"]["cues"][0]["text"])
        self.assertEqual(600000, ref["duration_ms"])
        self.assertEqual(2, ref["body_frames"][0][0])
        self.screens["1"]["hooks"][0]["reviewed"] = False
        self.assertEqual("10", self.plan(count=1)[0][0]["clips"][0]["source_id"])

    def test_ending_and_next_episode_reprise_do_not_fill_two_slots(self):
        self.add(9, 94000, beat="sustained")
        self.add(10, 100)
        self.add(17, 26000, score=4)
        self.assertEqual(["10", "17"], [u["clips"][0]["source_id"] for u, _ in self.plan()])

    def test_no_unreviewed_bridge_across_missing_episodes_or_short_runs(self):
        self.src = self.src[:4] + self.src[6:]
        self.add(4)
        self.assertEqual([], self.plan())
        self.screens["4"]["body_ok"] = False
        self.assertEqual([], self.plan())


if __name__ == "__main__":
    unittest.main()
