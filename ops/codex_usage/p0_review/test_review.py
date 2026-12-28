import json, tempfile, unittest
from unittest.mock import patch
from pathlib import Path
import review
from brief import assess, matched, copy_details
from metrics import summarize
from snapshot import events
from collections import Counter


class ReviewTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        review.atomic(self.dir / "report.json", {"sample": 1})

    def test_early(self):
        with (
            patch.object(review.time, "time", return_value=review.DUE - 1),
            patch.object(review, "make") as make,
            patch.object(review, "deliver") as deliver,
        ):
            self.assertEqual(review.run("run"), 0)
            make.assert_not_called()
            deliver.assert_not_called()
        self.assertEqual(review.PRIOR[1] - review.PRIOR[0], 259200)
        self.assertEqual(review.POST[1] - review.POST[0], 259200)
        self.assertEqual(review.DUE - review.POST[1], 360)

    def test_success_once(self):
        calls = []

        def send(*args):
            calls.append(args)
            return dict(result="sent", message_id="om_mock")

        for _ in range(2):
            self.assertEqual(review.deliver(self.dir, send), 0)
        self.assertEqual(calls, [("send", review.KEY)])

    def test_crash_before_receipt(self):
        review.atomic(self.dir / "delivery.json", {"status": "sending"})
        self.assertEqual(review.deliver(self.dir, lambda *args: self.fail("replay")), 70)

    def test_timeout_never_resends(self):
        calls = []

        def fail(*args):
            calls.append(args)
            raise TimeoutError

        for _ in range(2):
            self.assertEqual(review.deliver(self.dir, fail), 70)
        self.assertEqual(len(calls), 1)

    def test_rejected_only(self):
        self.assertEqual(review.deliver(self.dir, lambda *a: dict(result="rejected", code=1)), 1)
        self.assertEqual(review.deliver(self.dir, lambda *a: dict(result="sent", message_id="om_mock")), 0)
        r = json.loads((self.dir / "delivery.json").read_bytes())
        self.assertEqual((r["attempt"], r["status"], r["uuid"]), (2, "sent", review.KEY))

    def test_sample_and_cache(self):
        rows = [["story", 5, "draft", "m", "ok", 100, c, 3, 0, 103, "x"] for c in [0, None, 70]]
        d = dict(ledger=rows, batch_channels={"x": ["fb,x_tag_auto"]})
        z = copy_details(d)["共享或缺关联 · 生成"]
        self.assertEqual((z["n"], z["known"], z["zero"], z["gap"]), (3, 2, 1, 70))
        m = {
            "editor-no-apps-v1-cut-images2": dict(uncached_mean=30, covered=2, uncached=60),
            "editor-default-v1-cut-images2": dict(uncached_mean=75),
            "editor-default-v1-refine-images2": dict(uncached_mean=150),
        }
        self.assertEqual(matched(m), (2, 75, 30))

    def test_anonymous_transcript(self):
        p = self.dir / "fixture"

        def row(t, kind, **kw):
            return json.dumps(
                dict(timestamp=f"2026-12-28T12:34:0{t}+08:00", payload=dict(type=kind, **kw)),
                separators=(",", ":"),
            )

        p.write_text(
            "\n".join(
                [
                    row(0, "task_started"),
                    row(
                        1,
                        "function_call",
                        call_id="x",
                        name="wait",
                        arguments=json.dumps({"cell_id": "sample", "yield_time_ms": 1000}),
                    ),
                    row(2, "function_call_output", call_id="x", output="still running"),
                    row(3, "task_complete", duration_ms=3000),
                ]
            )
        )
        vals = list(events(p, *review.POST, True, Counter()))
        self.assertEqual([v[1] for v in vals], ["task_complete", "out", "tool", "task_started"])
        self.assertTrue(vals[1][2][2])
        self.assertEqual(vals[2][2][3][1], 1000)

    def test_context_is_not_a_start(self):
        context = dict(
            timestamp="2026-12-28T12:34:00+08:00", type="turn_context", payload=dict(model="model-a")
        )
        p = self.dir / "context"
        p.write_text(json.dumps(context))
        self.assertEqual(list(events(p, *review.POST, True, Counter()))[0][2]["model"], "model-a")
        t, e = review.POST
        turns = [
            [t * 1000, "x", "dm", 1, False, None, None, 0, 0, 0, None],
            [t * 1000 + 2, "x", "dm", 2, True, "task_complete", None, 0, 0, 0, None],
        ]
        tools = [["x", t * 1000 + i, "exec", 0, None, None] for i in (1, 3)]
        d = dict(
            start=t,
            end=e,
            report=dict(projects=[]),
            routes=[],
            ledger=[],
            tools=tools,
            polls=[],
            session=dict(dups=0, negative=0, diff=0, issues={}, rates=[], watch=[], events=[], turns=turns),
        )
        self.assertEqual(summarize(d)["feishu"]["all"]["exec_per_100_turns"], 100)

    def test_rate_separation_and_missing_data(self):
        t, e = review.POST
        rates = [
            [(t + i) * 1000, "x", None, plan, 10080, reset, used, "dm"]
            for i, (plan, reset, used) in enumerate(
                [("pro", 1, 30), ("pro", 2, 35), ("pro", 600, 3), ("prolite", 600, 7)]
            )
        ]
        d = dict(
            start=t,
            end=e,
            report=dict(warnings={}, projects=[], total_tokens=0),
            routes=[],
            ledger=[],
            tools=[],
            polls=[],
            gaps=[],
            session=dict(dups=0, negative=0, diff=0, issues={}, rates=rates, watch=[], events=[], turns=[]),
        )
        self.assertEqual(len(summarize(d)["quota"]), 3)
        card, stats = assess(d, d, {}, {}, True)
        self.assertTrue(card["header"]["title"]["content"].startswith("演练"))
        self.assertIn("采集时长或回执覆盖不足", card["elements"][-1]["content"])
        self.assertIsNone(stats["after"]["excluding_ad"])

        # A gap in another channel must not suppress a full-window ad assessment.
        d["report"].update(
            installed={"广告文案库": "2026-12-28T11:46:55+08:00"},
            projects=[dict(project="广告文案库", tokens=206, cache_records=2, records=2)],
        )
        d["ledger"] = [["ad", t, "multi", "m", "ok", 100, c, 3, 0, 103, "x"] for c in [0, 70]]
        d["batch_channels"] = {}
        d["gaps"] = ["tt"]
        card, stats = assess(d, d, {}, {}, False)
        self.assertIn("优先查广告 · 多剧", card["elements"][-1]["content"])
        self.assertIn("70 Token", card["elements"][-2]["content"])
        d["end"] -= 1
        card, _ = assess(d, d, {}, {}, False)
        self.assertIn("采集时长或回执覆盖不足", card["elements"][-1]["content"])


if __name__ == "__main__":
    unittest.main()
