import unittest
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory

from common import save
from director import verdict
from gpu_speech import validate_response
from production import backoff, choose, jobs
from scoring import LEGACY_VERSION as VERSION, totals


class Evidence(unittest.TestCase):
    def setUp(self):
        self.qa = dict(sha="ab", duration=630, frames=15750, delta=0, lufs=-15, peak=-2, observations=[])
        self.review = dict(
            sha="ab",
            safe=True,
            reason="逐项观察",
            opening="孩子开门",
            ending="来人是谁",
            opening_coherent=True,
            continuity="3秒等妈妈",
            scheme=VERSION,
            checks=[[5, 5, 4, 4, 4], [5, 5, 4, 4, 4], [5, 5, 4, 4], [5, 5, 4], [5, 5, 4]],
            evidence=[dict(t=t, fact=f"画面中人物正在行动{i}") for i, t in enumerate((3, 300, 620, 4, 215))],
        )
        self.review["pass"] = True
        self.grade()

    def grade(self):
        self.review["rubric"] = totals(self.review, self.qa["duration"])
        return verdict(self.qa, self.review)

    def test_no_free_points(self):
        self.assertEqual(sum(self.review["rubric"]), 90)
        self.assertTrue(self.grade())
        self.review["checks"][0][0] -= 1
        with self.assertRaises(ValueError):
            verdict(self.qa, self.review)
        self.assertFalse(self.grade())

    def test_full_range_and_veto(self):
        self.review["checks"] = [[5] * n for n in (5, 5, 4, 3, 3)]
        self.assertTrue(self.grade())
        self.assertEqual(sum(self.review["rubric"]), 100)
        for key in ("safe", "pass", "opening_coherent"):
            self.assertFalse(verdict(self.qa, {**self.review, key: False}))
        self.review["checks"][2][3] = 2
        self.assertFalse(self.grade())

    def test_paid_turn_requires_trigger_even_at_93(self):
        # Same source, the second cut ends on a resolved memory.
        from scoring import weak_points

        self.review["checks"] = [[4, 5, 5, 5, 5], [5, 5, 4, 4, 5], [5, 3, 5, 4], [5] * 3, [5, 4, 5]]
        self.assertFalse(self.grade())
        self.assertEqual(sum(self.review["rubric"]), 93)
        self.assertEqual(len(weak_points(self.review)), 1)
        self.review["checks"][2] = [5, 5, 5, 5]
        self.assertTrue(self.grade())
        for i, j in ((0, 1), (0, 4), (1, 1), (2, 3)):
            self.review["checks"][i][j] = 3
            self.assertFalse(self.grade())
            self.review["checks"][i][j] = 5
        self.review["evidence"][1]["t"] = 4
        self.assertFalse(self.grade())

    def test_invalid_evidence(self):
        self.review["evidence"][2]["t"] = 120
        self.assertFalse(self.grade())
        self.review["evidence"][2]["t"] = 900
        with self.assertRaises(ValueError):
            self.grade()
        self.review["evidence"][2]["t"] = 620
        self.review["checks"][2][3] = True
        with self.assertRaises(ValueError):
            self.grade()

    def test_audio_binding(self):
        r = dict(language="en", digest="a", engine="hk-large-v3", lines=[[0, 4, "Hello", []]])
        self.assertEqual(validate_response(r, "a", 4, "en"), r)
        for args in [("b", 4, "en"), ("a", 1, "en"), ("a", 4, "ja")]:
            with self.assertRaises(ValueError):
                validate_response(r, *args)


class Scheduling(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.d = Path(tmp.name)
        self.cap = {"x": {"en": 25, "ja": 16}, "fb": {"en": 120, "ja": 4}}
        self.plan = [
            dict(sid=str(n + 1), lang=lang, pay=9)
            for n, lang in enumerate(["it", "en", "ja", "en", "ja"] + ["en"] * 95)
        ]
        self.tasks = jobs(self.d, self.plan, [], {}, self.cap)

    def test_no_video_skips_one_day_without_changing_the_base_ranking(self):
        self.plan[1]["age"] = 1
        self.plan[3]["age"] = 5
        self.assertEqual(choose(self.tasks, set(), 3, Counter(), self.cap, 1, True)["row"]["sid"], "4")
        save(self.d / "unavailable/2.json", {"sid": "2"})
        pending = jobs(self.d, self.plan, [], {}, self.cap)
        self.assertNotIn("2", {j["row"]["sid"] for j in pending})
        fresh = jobs(self.d / "tomorrow", self.plan, [], {}, self.cap)
        self.assertEqual(choose(fresh, set(), 3, Counter(), self.cap, 1)["row"]["sid"], "2")

    def test_scoped_resumption(self):
        j = choose(self.tasks, set(), 3, Counter(), self.cap, 1)
        self.assertEqual((j["row"]["sid"], j["number"]), ("2", 1))
        q = choose(self.tasks, {1}, 3, Counter(en=1), self.cap, 1)
        self.assertEqual((q["row"]["sid"], q["number"]), ("3", 2))
        saved = [{"row": q["row"], "number": 2}]
        pending = jobs(self.d, self.plan, saved, {}, self.cap)
        self.assertEqual(choose(pending, {2}, 3, Counter(), self.cap, 2)["number"], 1)
        self.assertEqual(choose(pending, {1, 2}, 3, Counter(), self.cap, 2)["number"], 3)
        self.assertIsNone(choose(pending, {1, 2, 3}, 3, Counter(), self.cap, 2))

    def test_50_unique_out_of_order(self):
        got, sids, active = set(), set(), []
        while len(got) < 50:
            while len(active) < 6:
                j = choose(self.tasks, got | {a["number"] for a in active}, 50, Counter(), self.cap, 1)
                if not j:
                    break
                active.append(j)
            j = active.pop()
            got.add(j["number"])
            sids.add(j["row"]["sid"])
        self.assertEqual(got, set(range(1, 51)))
        self.assertEqual(len(sids), 50)
        self.assertEqual(active, [])

    def test_provider_outage_does_not_claim_or_reject(self):
        j = choose(self.tasks, set(), 2, Counter(), self.cap, 1)
        backoff(j, self.tasks, "provider")
        self.assertIsNone(j["number"])
        self.assertFalse((self.d / "rejects").exists())
        k = choose(self.tasks, set(), 2, Counter(), self.cap, 2)
        self.assertNotEqual(j["row"], k["row"])
        self.assertEqual(k["number"], 1)
        save(k["root"] / "v1/plan.json", {"a": 1})
        backoff(k, self.tasks, "busy", True)
        self.assertEqual(choose(self.tasks, set(), 2, Counter(), self.cap, 3)["number"], 2)
        self.assertIsNone(choose(self.tasks, {2}, 2, Counter(), self.cap, 3))


class Sources(unittest.TestCase):
    class Down(Exception):
        code = "provider_read_failed"

    class Content:
        def __init__(self, status, data):
            from unittest.mock import Mock

            self.provider = Mock()
            self.provider._post.return_value = Mock(status_code=status, json=lambda: data)

        def episodes(self, sid, refresh):
            r = self.provider._post("/api/story/getepislist", {"story_id": sid, "project_type": 2})
            if r.status_code != 200 or r.json()["code"] != 200:
                raise Sources.Down()
            return {"list": r.json()["data"]}

    def test_only_explicit_empty_is_terminal(self):
        from sample import episode_list, NoSourceToday

        gap = dict(code=-1, message="The video cannot be empty. Please check.", data=None)
        ct = self.Content(200, gap)
        orig = ct.provider
        with self.assertRaises(NoSourceToday):
            episode_list(ct, "123")
        self.assertIs(ct.provider, orig)
        orig._post.assert_called_once()
        for status, payload in [(429, gap), (500, gap), (200, dict(gap, message="busy")),
                                (200, dict(gap, code=429)), (200, dict(gap, data=[1]))]:
            with self.assertRaises(Sources.Down):
                episode_list(self.Content(status, payload), "123")
        self.assertEqual(episode_list(self.Content(200, {"code": 200, "data": [1, 2]}), "123"), [1, 2])


class SpeechTests(unittest.TestCase):
    def test_reject_bad_audio(self):
        import hashlib
        import io
        import json

        from speech_worker import packet

        data = b"x" * 90
        hdr = dict(size=len(data), lang="en", digest=hashlib.sha256(data).hexdigest())

        def read(a, b):
            return packet(io.BytesIO(json.dumps(a).encode() + b"\n" + b))

        self.assertEqual(read(hdr, data)[-1], data)
        for head, pcm in (
            (hdr, data[:-1]),
            (hdr, b"m" + data[1:]),
            ({**hdr, "size": 32000000}, data),
            ({**hdr, "lang": "not a code"}, data),
            ({**hdr, "digest": "wrong"}, data),
        ):
            with self.assertRaises(ValueError):
                read(head, pcm)


def check_isolation():
    import cut_report as report
    import owner

    return Path(report.__file__).resolve().parent == Path(owner.__file__).resolve().parent


class SpawnTests(unittest.TestCase):
    def test_sibling_module_collision(self):
        import multiprocessing
        import sys
        from concurrent.futures import ProcessPoolExecutor

        with TemporaryDirectory() as tmp:
            (Path(tmp) / "report.py").write_text("raise RuntimeError('shadowed')", encoding="utf8")
            sys.path.insert(0, tmp)
            try:
                with ProcessPoolExecutor(
                    max_workers=1, mp_context=multiprocessing.get_context("spawn")
                ) as pool:
                    self.assertTrue(pool.submit(check_isolation).result(timeout=30))
            finally:
                sys.path.remove(tmp)


class ProductionDay(unittest.TestCase):
    def test_recover_before_morning_timer(self):
        import datetime as dt
        from unittest.mock import patch
        import owner

        with TemporaryDirectory() as tmp, patch.object(owner, "ROOT", Path(tmp)):
            save(Path(tmp) / "days" / "20261215" / "meta.json", {"target": 30})
            for hour, minute, expected in [(0, 1, "20261215"), (7, 1, "20261215"), (8, 25, "20261216")]:
                self.assertEqual(owner.operational_day(dt.datetime(2026, 12, 16, hour, minute)), expected)
            save(Path(tmp) / "days" / "20261216" / "meta.json", {"target": 50})
            self.assertEqual(owner.operational_day(dt.datetime(2026, 12, 16, 4)), "20261216")


class ShortSubtitles(unittest.TestCase):
    def test_question_between_second_marks(self):
        from audit import review_points

        points = review_points(17165, 525, [21.0, 148.0], False)
        self.assertTrue(any(22.56 <= f / 25 <= 22.84 for f in points))
        self.assertTrue(any(23.6 <= f / 25 <= 24.0 for f in points))
        self.assertIn(513, points)
        self.assertIn(533, points)

    def test_full_review_within_model_budget(self):
        from audit import review_points

        points = review_points(30000, 282, [11.28] + [45.36 + 28.24 * i for i in range(35)], True)
        self.assertLessEqual(len(points), 11 * 36)
        self.assertIn(281, points)
        self.assertIn(283, points)


class RevisionTests(unittest.TestCase):
    def test_respect_content_veto_when_selecting_base(self):
        from director import best_previous

        cut = dict(cold=[], body=[[1, 0, 650]])
        weak = dict(cold=[], body=[[1, 2, 650]])
        good = dict(safe=True, opening_coherent=True, rubric=[22, 22, 19, 13, 13])
        good["pass"] = True
        high = dict(safe=True, opening_coherent=True, rubric=[25, 24, 20, 14, 15])
        high["pass"] = False
        self.assertEqual(best_previous([(cut, good), (weak, high)])["previous"], cut)


class ReceiptPolling(unittest.TestCase):
    def test_skip_only_zero_duration(self):
        from unittest.mock import Mock
        from owner import pending_duration

        rt = Mock()
        rt.q.return_value = [[1, 0], [2, 673], [3, 0]]
        pending = [dict(state="waiting_duration", material=str(i)) for i in [1, 2, 4]]
        pending.append(dict(state="uncertain", material="3"))
        self.assertEqual(pending_duration(rt, pending), {"1"})
        rt.q.assert_called_once()
        self.assertIn("1,2,4", rt.q.call_args.args[0])
        self.assertEqual(pending_duration(rt, [pending[-1]]), set())
        with self.assertRaises(ValueError):
            pending_duration(rt, pending + pending[:1])
