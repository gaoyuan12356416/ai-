"""Offline tests. All owner data and requests in these tests are fixtures."""
import contextlib
import io
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

import channel as c
import watch as w


DAY = "2026-12-18"
TOMORROW = "2026-12-19"


def page(rows, total=None, index=1, day=DAY, **changes):
    n = len(rows) if total is None else total
    return dict(dict(total=n, source_total=n, query_date=day, project_type=2,
                     page_index=index, fetched_at=day + "T01:02:03+00:00",
                     list=[dict(story_id=str(i + 100 * (index-1)), resource_id=v)
                           for i, v in enumerate(rows)]), **changes)


class SnapshotTests(unittest.TestCase):
    def test_order_mapping_and_pagination(self):
        pages = [page(["A", "B"] * 50, 103), page(["", "B", "C"], 103, 2)]
        queries = []
        def response(q):
            queries.append(q)
            return pages.pop(0)
        snap = w.recommendations(DAY, response)
        self.assertEqual(snap["ids"], ["A", "B", "C"])
        self.assertEqual(snap["missing"], ["100"])
        self.assertEqual([q["refresh"] for q in queries], ["1", "0"])
        self.assertEqual([q["page_index"] for q in queries], ["1", "2"])
        self.assertTrue(all(q["project_type"] == "2" and q["query_date"] == DAY for q in queries))

    def test_incomplete_and_wrong_snapshot(self):
        for last in [page([], 101, 2), page(["Z"], 101, 2, resource_mapping_error="busy"),
                     page(["Z"], 101, 2, fetched_at=DAY+"T01:03:03+00:00"),
                     page(["Z"], 101, 2, project_type=1), page(["Z"], 101, 2, day=TOMORROW),
                     page(["Z"], 101, 2, list=[dict(story_id="5", resource_id="Z")])]:
            pages = [page(["A"] * 100, 101), last]
            with self.assertRaises(c.Problem):
                w.recommendations(DAY, lambda q: pages.pop(0))
        self.assertEqual(w.recommendations(DAY, lambda q: page([]))["ids"], [])
        self.assertEqual(w.recommendations(DAY, lambda q: page([""]))["ids"], [])

    def test_beijing_date_boundary(self):
        snap = w.recommendations(DAY, lambda q: page(["A"], fetched_at="2026-12-17T16:01:00Z"))
        self.assertEqual(snap["day"], DAY)
        with self.assertRaises(c.Problem):
            w.recommendations(DAY, lambda q: page(["A"], fetched_at="2026-12-17T15:59:59Z"))

    def test_outage_only_reconciles(self):
        with patch.object(w, "fetch", side_effect=TimeoutError("sensitive")), \
                patch.object(w, "run_channels") as run, contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(w.tick("run"), 1)
            self.assertNotIn("sensitive", out.getvalue())
            self.assertEqual(run.call_args.args[0], "reconcile")

    def test_channels_are_independent(self):
        with patch.object(w.subprocess, "run", side_effect=[TimeoutError(), types.SimpleNamespace(returncode=0)]) as m, \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(w.run_channels("run", dict(day=DAY)), 1)
            self.assertEqual([x.args[0][-1] for x in m.call_args_list], ["fb", "x"])


def pool(ids):
    return dict(kind="drama", id_type="resource_id", ids=ids)


def normalize(obj):
    assert obj == pool(obj["ids"]) and 0 < len(obj["ids"]) <= 200
    return obj


def valid(kind, value):
    if kind != "resource_id" or value == "bad!":
        raise ValueError()
    return value


class ChannelTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.day = DAY
        self.sent = []
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.multiple(c, ROOT=root, FB=root/"fb.db", SUB=root/"sub.db",
                                                day_now=lambda: self.day))
        self.stack.enter_context(patch.object(c, "profile", return_value=({}, 5)))
        self.stack.enter_context(patch.object(c, "sender", side_effect=lambda lane, a: lambda d: self.send(lane, d)))
        self.stack.enter_context(patch.dict(sys.modules, {
            "features.hit_drama_target": types.SimpleNamespace(identifier=valid),
            "features.publish_candidate_pool": types.SimpleNamespace(normalize=normalize),
        }))
        self.stack.enter_context(patch.object(c, "progress", return_value={}))
        self.fb = self.stack.enter_context(contextlib.closing(sqlite3.connect(c.FB)))
        self.x = self.stack.enter_context(contextlib.closing(sqlite3.connect(c.SUB)))
        self.fb.execute("""CREATE TABLE fb_auto_due_slot(id INTEGER PRIMARY KEY,template_id,slot_key UNIQUE,
                            status,run_id,candidate_json,error_code,created_at_utc)""")
        self.x.execute("""CREATE TABLE submission(id INTEGER PRIMARY KEY,template_id,operation UNIQUE,
                           state,run_id,request,owner,created)""")
        self.logs = {k: self.stack.enter_context(contextlib.closing(c.ledger(k, True))) for k in c.TEMPLATES}

    def native(self, lane, ids, key="manual", kind="drama", time=None, template=None):
        body = c.payload(lane, 5, key, ids)
        body["candidate_pool"]["kind"] = kind
        tid = template or c.TEMPLATES[lane]
        t = c.datetime.fromisoformat(time or self.day+"T01:00:00+00:00")
        if lane == "x":
            with self.x:
                self.x.execute("INSERT INTO submission VALUES(NULL,?,?,'queued',NULL,?,?,?)",
                               (tid, key, json.dumps(body), c.OPERATOR, int(t.timestamp())))
        else:
            frozen = dict(request=body, actor=dict(user_id=c.OPERATOR))
            with self.fb:
                self.fb.execute("INSERT INTO fb_auto_due_slot VALUES(NULL,?,?,'prepared',627,?,'',?)",
                                (tid, "manual:candidate-pool:"+key, json.dumps(frozen), t.isoformat()))

    def send(self, lane, body):
        ids = body["candidate_pool"]["ids"]
        self.assertEqual(body["candidate_pool"], pool(ids))
        key = body["idempotency_key" if lane == "x" else "operation_id"]
        self.assertTrue(8 <= len(key) <= 70)
        self.assertEqual(c.operation(lane, self.day, ids), key)
        if lane == "x":
            self.assertIs(body["confirmed"], True)
        self.sent.append((lane, ids))
        self.native(lane, ids, key)

    def tick(self, lane, ids, action="run"):
        with contextlib.redirect_stdout(io.StringIO()) as s:
            status = c.process(action, lane, dict(day=self.day, eligible=ids), self.logs[lane])
        return status, json.loads(s.getvalue().strip().splitlines()[-1])

    def test_existing_manual_native_and_day_boundary(self):
        for lane in c.TEMPLATES:
            self.native(lane, ["A"], time="2026-12-17T16:00:00+00:00")
            self.native(lane, ["B"], key="material", kind="material")
            self.native(lane, ["B"], key="old", time="2026-12-17T15:59:59+00:00")
            self.native(lane, ["C"], key="different", template=123)
            self.tick(lane, ["A", "B", "C"])
        self.assertEqual(self.sent, [("fb", ["B", "C"]), ("x", ["B", "C"])])
        self.assertEqual(w.unchecked(self.day, ["A", "B", "C", "D"]), ["D"])
        self.assertEqual(w.unchecked(TOMORROW, ["A", "B"]), ["A", "B"])

    def test_daily_first_then_only_increments_across_restarts(self):
        self.tick("x", [])
        self.tick("x", ["A", "B", "B", "bad!"])
        self.logs["x"].close()
        self.logs["x"] = self.stack.enter_context(contextlib.closing(c.ledger("x", True)))
        self.tick("x", ["B"])
        self.tick("x", ["C", "B", "A", "D"])
        self.tick("x", ["D", "C", "A"])
        self.day = TOMORROW
        self.tick("x", ["A", "C"])
        self.assertEqual(self.sent, [("x", ["A", "B"]), ("x", ["C", "D"]), ("x", ["A", "C"])])

    def test_one_lane_already_submitted_other_still_gets_full_pool(self):
        self.native("fb", ["A", "B"])
        self.tick("fb", ["B", "A"])
        self.tick("x", ["B", "A"])
        self.assertEqual(self.sent, [("x", ["B", "A"])])

    def test_ambiguous_only_blocks_original_ids_and_late_receipt_is_read(self):
        with patch.object(self, "send", side_effect=TimeoutError()):
            status, report = self.tick("fb", ["A"])
        self.assertEqual(status, 1)
        self.assertEqual(report["batches"][0]["state"], "unknown")
        self.tick("fb", ["A", "B"])
        self.native("fb", ["A"], key=c.operation("fb", DAY, ["A"]))
        status, report = self.tick("fb", ["A", "B"])
        self.assertEqual(status, 0)
        self.assertEqual(self.sent, [("fb", ["B"])])
        self.assertTrue(all(r["state"] == "prepared" for r in report["batches"]))

    def test_lost_response_after_commit_does_not_replay(self):
        original = self.send
        def lost(lane, data):
            original(lane, data)
            raise TimeoutError()
        with patch.object(self, "send", side_effect=lost):
            self.assertEqual(self.tick("x", ["A"])[0], 0)
        self.tick("x", ["A"])
        self.assertEqual(self.sent, [("x", ["A"])])

    def test_preflight_rejection_can_recover_without_duplicate(self):
        with patch.object(self, "send", side_effect=c.Problem("fb_auto_live_gate_closed")):
            self.assertEqual(self.tick("fb", ["A"])[0], 1)
        self.assertEqual(w.unchecked(self.day, ["A"]), ["A"])
        self.tick("fb", ["A"])
        self.tick("fb", ["A"])
        self.assertEqual(self.sent, [("fb", ["A"])])

    def test_crash_before_reply_never_expires_and_no_past_replay(self):
        with patch.object(self, "send", side_effect=KeyboardInterrupt()), self.assertRaises(KeyboardInterrupt):
            self.tick("x", ["A"])
        self.assertEqual(self.tick("x", ["A"])[0], 1)
        self.day = TOMORROW
        self.native("x", ["A"], key=c.operation("x", DAY, ["A"]), time=DAY+"T04:00:00+00:00")
        self.tick("x", ["B"])
        self.assertEqual(self.sent, [("x", ["B"])])
        old = self.logs["x"].execute("SELECT record FROM batches WHERE day=?", (DAY,)).fetchone()
        self.assertEqual(json.loads(old[0])["state"], "queued")

    def test_preview_has_no_side_effects(self):
        self.native("fb", ["A"])
        status, report = self.tick("fb", ["A", "B"], "preview")
        self.assertEqual((status, report["preview_ids"]), (0, ["B"]))
        self.assertFalse(self.sent)
        self.assertFalse(self.logs["fb"].execute("SELECT * FROM batches").fetchall())

    def test_native_limit_is_not_silent_truncation(self):
        ids = [f"X{i}" for i in range(203)]
        self.tick("x", ids)
        self.assertEqual(self.sent, [("x", ids[:200]), ("x", ids[200:])])

    def test_receipt_mismatch_cannot_confirm_original_or_replay(self):
        with patch.object(self, "send", side_effect=TimeoutError()):
            self.tick("x", ["A"])
        self.native("x", ["B"], key=c.operation("x", DAY, ["A"]))
        status, report = self.tick("x", ["A"])
        self.assertEqual((status, report["batches"][0]["state"]), (1, "conflict"))
        self.assertFalse(self.sent)


if __name__ == "__main__":
    unittest.main()
