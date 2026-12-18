import unittest
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch, Mock
from types import SimpleNamespace
from common import now, load
from selection import rank_pool
from director import checked, verdict, too_close
import library


class EditingTests(unittest.TestCase):
    def setUp(self):
        self.cut = dict(
            suitable=True,
            cold=[[2, 110, 119]],
            body=[[1, 0, 315], [2, 0, 310]],
            hook="We met again.",
            close="Who is he?",
            angle="重逢后的选择",
            payoff="门外的真相",
            title_zh="失去记忆的他",
        )
        self.src = {"episodes": [dict(ep=i, dur=380, lines=[]) for i in (1, 2)]}
        self.row = dict(pay=3)
        self.q = dict(sha="a", duration=640, frames=16000, delta=0, peak=-1.5, lufs=-15.4, observations=[])
        self.m = dict(
            sha="a",
            rubric=[22, 22, 18, 14, 14],
            safe=True,
            reason="揭晓前切出",
            opening="男主打电话",
            opening_coherent=True,
            continuity="第9秒从未接来电回到最初的约定",
            ending="电话接通了",
        )
        self.m["pass"] = True

    def test_editor_max_for_every_stage(self):
        import mobo_editor as ed

        def done(args, **kwargs):
            self.assertEqual(args[args.index("-m") + 1], "gpt-6.3-astra")
            self.assertIn('model_reasoning_effort="max"', args)
            Path(args[args.index("-o") + 1]).write_text("{}", encoding="utf8")
            return SimpleNamespace(stdout=b'{"type":"turn.completed"}', returncode=0)

        with (
            tempfile.TemporaryDirectory() as temp,
            patch.object(ed, "WORK", Path(temp)),
            patch.object(ed, "record_usage"),
            patch.object(ed.subprocess, "run", side_effect=done),
        ):
            for stage in ("selection", "cut", "refine", "review", "seams", "recap"):
                ed.call("test", stage=stage)
            records = list(Path(temp).glob("receipts/*/*.json"))
            self.assertEqual(len(records), 6)
            self.assertTrue(all(load(p)["effort"] == "max" for p in records))

    def test_editor_rate_limit_does_not_downgrade(self):
        import mobo_editor as ed

        busy = SimpleNamespace(stdout=b"", stderr=b"usage limit", returncode=1)
        with (
            tempfile.TemporaryDirectory() as temp,
            patch.object(ed, "WORK", Path(temp)),
            patch.object(ed.time, "sleep"),
            patch.object(ed, "record_usage"),
            patch.object(ed.subprocess, "run", return_value=busy) as run,
        ):
            with self.assertRaises(ed.EditorBusy):
                ed.call("test", stage="cut")
            self.assertEqual(run.call_count, 2)
            for invocation in run.call_args_list:
                self.assertIn("gpt-6.3-astra", invocation.args[0])
                self.assertIn('model_reasoning_effort="max"', invocation.args[0])

    def test_select(self):
        base = dict(
            story_id="1",
            lang_id=3,
            is_show=1,
            payepisfrom=7,
            story_name="Story",
            source_publish_time=str(now().date()),
        )
        rows = [
            base,
            {**base, "story_id": "2", "is_show": 0},
            {**base, "story_id": "3", "source_publish_time": "2099-01-01"},
            {**base, "story_id": "4", "payepisfrom": 1},
        ]
        results = rank_pool(
            {r["story_id"]: r for r in rows}, [{"1": {"rec_age": 0, "spend7": 20, "paid7": 1}}], {}, now()
        )
        self.assertEqual([r["sid"] for r in results], ["1"])
        self.assertEqual(results[0]["lane"], "推荐")

    def test_linear_has_no_fake_time_jump(self):
        from render import timeline

        a = checked({**self.cut, "cold": [], "transition": "soft"}, self.row, self.src)
        self.assertEqual(a["structure"], "linear")
        self.assertEqual(a["transition"], "none")
        self.assertEqual([x[3] for x in timeline(a)], [["hook", 150], None])
        self.assertTrue(too_close(a, a))
        self.assertTrue(too_close(a, self.cut))
        self.assertTrue(too_close(self.cut, a))

    def test_reject_pair_of_teasers(self):
        for cold in ([[2, 100, 105], [2, 109, 119]], [[2, 110, 119], [1, 130, 135]], [[1, 0, 17]]):
            with self.assertRaises(ValueError):
                checked({**self.cut, "cold": cold}, self.row, self.src)

    def test_rewind_cue(self):
        from render import timeline

        for mode in ["native", "label", "soft"]:
            a = checked({**self.cut, "transition": mode}, self.row, self.src)
            self.assertEqual(a["structure"], "flashback")
            self.assertEqual(
                [x[3] for x in timeline(a)], [["hook", 150], None if mode == "native" else ["back", 48], None]
            )
        with self.assertRaises(ValueError):
            checked({**self.cut, "transition": "none"}, self.row, self.src)

    def test_wash_only_on_rewind_edge(self):
        from splice import wash

        self.assertEqual(wash(None, 10), "")
        self.assertIn("eq(n,8)", wash("out", 10))
        self.assertIn("eq(n,0)", wash("in", 10))
        self.assertEqual((wash("out", 10) + wash("in", 10)).count("drawbox"), 5)

    def test_confusing_start_cannot_pass(self):
        best = {**self.m, "rubric": [25, 25, 20, 15, 15]}
        self.assertFalse(verdict(self.q, {**best, "opening_coherent": False}))
        self.assertFalse(verdict(self.q, {**best, "continuity": ""}))
        del best["opening_coherent"]
        self.assertFalse(verdict(self.q, best))

    def test_excludes_paid(self):
        self.cut["cold"] = [[3, 0, 9]]
        with self.assertRaises(ValueError):
            checked(self.cut, self.row, self.src)

    def test_no_short_body(self):
        self.cut["body"] = [[1, 0, 300], [2, 0, 300]]
        with self.assertRaises(ValueError):
            checked(self.cut, self.row, self.src)

    def test_recut_starts_with_better_take(self):
        from director import best_previous

        feedback = [
            (self.cut, self.m),
            ({**self.cut, "title_zh": "other"}, {**self.m, "rubric": [20, 20, 16, 13, 13]}),
        ]
        result = best_previous(feedback)
        self.assertEqual(result["previous"], self.cut)
        self.assertEqual(result["at_output_seconds_episode_in_out"][-1], [324, 2, 0, 310])
        self.assertIsNone(best_previous([(self.cut, {**self.m, "safe": False})]))

    def test_server_editor_filters_candidate_ids(self):
        from mobo_editor import selection

        with (
            tempfile.TemporaryDirectory() as tmp,
            patch(
                "mobo_editor.call",
                return_value={
                    "picks": [{"sid": "9"}, {"sid": "3", "angle": "first"}, {"sid": "3", "angle": "last"}]
                },
            ) as call,
        ):
            source = [{"sid": str(i)} for i in range(1, 4)]
            d = Path(tmp) / "20261215"
            got = selection(d, source)
            self.assertEqual([r["sid"] for r in got], ["3", "1", "2"])
            self.assertEqual(selection(d, source), got)
            self.assertEqual(call.call_count, 1)

    def test_near_copy(self):
        a = checked(self.cut, self.row, self.src)
        self.assertTrue(too_close(a, {**a, "cold": [[1, 120, 129]], "body": [[1, 10, 315], [2, 0, 341]]}))
        self.assertFalse(too_close(a, dict(cold=[[4, 12, 18]], body=[[5, 12, 318], [6, 2, 330]])))

    def test_rubric(self):
        self.assertTrue(verdict(self.q, self.m))
        self.assertFalse(verdict(self.q, {**self.m, "rubric": [22, 22, 18, 13, 14]}))
        self.assertFalse(verdict(self.q, {**self.m, "safe": False}))
        self.assertFalse(verdict(self.q, {**self.m, "pass": False}))
        for change in [dict(delta=0.16), dict(sha="altered"), dict(observations=["black"]), dict(peak=1)]:
            with self.assertRaises(ValueError):
                verdict({**self.q, **change}, self.m)

    def test_unknown_outcome_is_never_reposted(self):
        client = Mock()
        client.return_value.post.side_effect = TimeoutError()
        slot = dict(req={}, row={}, state="online")
        with (
            tempfile.TemporaryDirectory() as home,
            patch.dict(
                sys.modules,
                {"features.video_editing.material_source": SimpleNamespace(MaterialSource=client)},
            ),
            patch.object(library, "valid_owner"),
            patch.object(library, "current"),
            patch.object(library, "reconcile", return_value=False),
        ):
            f = Path(home) / "slot.json"
            with self.assertRaises(TimeoutError):
                library.advance(SimpleNamespace(app=None), None, f, slot)
            saved = load(f)
            self.assertEqual(saved["state"], "uncertain")
            library.advance(SimpleNamespace(app=None), None, f, saved)
            self.assertEqual(client.return_value.post.call_count, 1)

    def test_waiting_for_backend(self):
        req = {
            k: k
            for k in [
                "category",
                "language",
                "name",
                "url",
                "content_sign",
                "user_id",
                "initiator",
                "remark",
                "tag_name",
            ]
        }
        req["content_id"] = "12"
        x = dict(state="accepted", req=req, receipt="8", qa=self.q)
        row = {
            **req,
            "product": "社媒moboreel",
            "type": 2,
            "data_source_id": "12",
            "data_source": 6,
            "is_delete": 0,
            "video_duration": 0,
            "id": 5,
        }
        rt = SimpleNamespace(
            q=lambda s: [row], sql=SimpleNamespace(receipt=lambda k: [dict(id=8, source_id=5, source_type=3)])
        )
        with patch.dict(
            sys.modules, {"features.video_editing.material_source": SimpleNamespace(_literal=str)}
        ):
            library.reconcile(rt, x)
            self.assertEqual(x["state"], "waiting_duration")
            row["video_duration"] = 640
            self.assertTrue(library.reconcile(rt, x))
            self.assertEqual(x["state"], "verified")
            row["remark"] = "wrong"
            with self.assertRaises(ValueError):
                library.reconcile(rt, x)


if __name__ == "__main__":
    unittest.main()
