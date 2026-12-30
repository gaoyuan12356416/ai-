from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from features.social_daily_report import readiness
from features.social_daily_report.collector import present
from scripts import social_publisher_daily_report as cli
from test_social_daily_report import fixture
from test_social_daily_preparation import FixedClock


class IncomeTests(unittest.TestCase):
    day = "2026-12-29"

    def setUp(self):
        self.evidence = {s: dict(site=s, ads=2, orders=1, stale=0) for s in readiness.SITES}
        self.evidence["h5"] = dict(site="h5", feed=5, stale=0, iap=0, iaa=0)
        self.bill = dict(state="complete", iaa_sites=readiness.SITES, raw=dict(payment_orders=5),
                         h5=dict(state="no_match", iap_cents=0, iaa_cents=0))
        self.report = present(fixture(), self.day)
        self.report["quality"]["billing"] = self.bill

    def check(self):
        with patch.object(readiness, "query_rows", return_value=list(self.evidence.values())) as read, \
                patch.object(readiness, "read_settings", return_value={}):
            evidence, missing = readiness.check_income(self.day, "fixture")
            sql = read.call_args.args[1]
            self.assertIn("dt='20261229'", sql)
            self.assertIn("idx_site_event_name_time", sql)
            return missing

    def test_coverage_not_nonzero_income(self):
        self.assertEqual(self.check(), [])
        readiness.require_income(self.report, self.evidence)
        self.evidence["2310"]["ads"] = 0
        self.evidence["2116"]["stale"] = 1
        self.evidence.pop("2250")
        self.evidence["h5"]["feed"] = 0
        self.assertCountEqual(self.check(), ["2116", "2250", "2310", "h5"])
        for s in self.evidence.values():
            s["orders"] = 0
        self.assertIn("af_purchase", self.check())

    def test_collected_or_prepared_amounts_must_match(self):
        for change in [dict(iaa_sites=[]), dict(h5=dict(state="pending")), dict(raw=dict(payment_orders=4)),
                       dict(h5=dict(state="matched", iap_cents=1, iaa_cents=0))]:
            self.report["quality"]["billing"] = dict(self.bill, **change)
            with self.assertRaisesRegex(ValueError, "daily_report_income_pending"):
                readiness.require_income(self.report, self.evidence)

    def test_not_frozen_until_fresh_and_cached_income_change_forces_collection(self):
        FixedClock.value = FixedClock(2026, 12, 30, 10, 30, tzinfo=cli.BEIJING)
        with tempfile.TemporaryDirectory() as tmp, redirect_stdout(StringIO()), \
                patch.object(cli, "datetime", FixedClock), patch.object(cli, "check_counts", return_value=({}, [])), \
                patch.object(cli, "check_income", return_value=(self.evidence, ["2049"])) as check, \
                patch.object(cli, "collect", return_value=self.report) as collect, \
                patch.object(cli, "send_card", return_value=dict(message_id="ok")) as send:
            args = ["--state-dir", tmp, "--poll"]
            self.assertEqual(cli.main(args), 0)
            self.assertFalse((Path(tmp) / "reports" / self.day).exists())
            send.assert_not_called()
            collect.assert_not_called()
            check.return_value = self.evidence, []
            with patch.object(cli.prepared, "load", return_value={"count_source": {}, "income_source": {"old": 1}}):
                self.assertEqual(cli.main(args), 0)
            self.assertEqual(cli.main(args), 0)
            collect.assert_called_once()
            send.assert_called_once()
            self.assertTrue(send.call_args.args[2]["config"]["update_multi"])
            self.assertEqual(check.call_count, 2)
