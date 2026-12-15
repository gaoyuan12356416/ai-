import datetime as dt
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import publish as p
from common import save


class MaterialHandoff(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.d = Path(temp.name) / "20261216"
        save(self.d / "meta.json", {"target": 2})
        self.receipt = {"state": "created", "run": 72, "plan": 40, "error": ""}
        self.data = [(1, "1", "10"), (2, "2", "11")]

    def test_daily_clock(self):
        for hr, day, n, expected in (
            (11, 16, 2, True),
            (18, 16, 1, False),
            (7, 17, 1, False),
            (8, 17, 1, True),
            (9, 17, 0, False),
        ):
            self.assertEqual(p.ready(self.d, "D", n, dt.datetime(2026, 12, day, hr)), expected)
        self.assertTrue(p.ready(self.d, "A", 1, dt.datetime(2026, 12, 16, 1)))

    def mocks(self):
        for func, result in {
            "batch": self.data,
            "profile": ({}, 7),
            "verified": ["1", "2"],
            "lookup": None,
            "existing": set(),
            "submit": {},
            "progress": {},
        }.items():
            ctx = patch.object(p, func, return_value=result)
            setattr(self, func, ctx.start())
            self.addCleanup(ctx.stop)

    def test_adopt_existing_native_plan(self):
        self.mocks()
        self.lookup.return_value = self.receipt
        self.assertEqual(p.process(self.d, "D", "fb", "run")["run"], 72)
        self.submit.assert_not_called()
        self.existing.assert_not_called()

    def test_dry_has_no_side_effects(self):
        self.mocks()
        self.existing.return_value = {"1"}
        self.assertEqual(p.process(self.d, "D", "x", "dry")["ids"], ["2"])
        self.assertFalse(list(self.d.glob("handoff*")))
        self.submit.assert_not_called()

    def test_recheck_and_confirm_once(self):
        self.mocks()
        self.existing.side_effect = [set(), {"2"}]
        self.lookup.side_effect = [None, None, self.receipt, self.receipt]
        for _ in range(2):
            self.assertEqual(p.process(self.d, "D", "x", "run")["run"], 72)
        self.assertEqual(self.submit.call_count, 1)
        self.assertEqual(self.submit.call_args.args[-1], ["1"])

    def test_transport_exception_never_resubmits(self):
        self.mocks()
        self.submit.side_effect = TimeoutError()
        self.assertEqual(p.process(self.d, "D", "fb", "run")["state"], "reconcile")
        self.assertEqual(p.process(self.d, "D", "fb", "run")["state"], "reconcile")
        self.lookup.return_value = self.receipt
        self.assertEqual(p.process(self.d, "D", "fb", "run")["run"], 72)
        self.submit.assert_called_once()

    def test_only_verified_rows_can_run(self):
        self.mocks()
        self.verified.return_value = ["1"]
        self.existing.return_value = {"1"}
        self.assertEqual(p.process(self.d, "D", "fb", "run")["state"], "already_handled")
        self.submit.assert_not_called()

    def test_external_evidence(self):
        rows = [
            {"status": s, "unknown_outcome": u, "material_id": "1", "external_id": v}
            for s, u, v in (
                ("published", 0, "done"),
                ("unknown", 1, "maybe"),
                ("published", 0, ""),
                ("ready", 0, ""),
            )
        ]
        with patch.object(p, "rows", return_value=rows):
            summary = p.progress("fb", 72, ["1"])
            self.assertEqual((summary["posts"], summary["unknown"]), (1, 1))
            with self.assertRaises(ValueError):
                p.progress("fb", 72, ["2"])

    def test_reject_changed_frozen_candidate(self):
        frozen = {
            "actor": {"user_id": p.USER},
            "request": {"operation_id": "op", "candidate_pool": {"kind": "material", "ids": ["2"]}},
        }
        with patch.object(p, "rows", return_value=[{"candidate_json": json.dumps(frozen)}]):
            with self.assertRaises(ValueError):
                p.lookup("fb", "op", ["1"])

    def test_verified_needs_valid_review(self):
        save(self.d / "slot-01.json", {"state": "reviewed"})
        self.assertEqual(p.batch(self.d, "D"), [])
        save(self.d / "slot-01.json", {"state": "verified", "receipt": "", "qa": {}, "mark": {}})
        with self.assertRaises(ValueError):
            p.batch(self.d, "D")


if __name__ == "__main__":
    unittest.main()
