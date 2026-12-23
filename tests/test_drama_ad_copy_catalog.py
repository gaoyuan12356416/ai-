"""Checks for the independent read-only collector. No live credentials needed."""

import json
import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import patch

from features.drama_ad_copy import catalog as c


NOW = int(datetime.fromisoformat("2026-12-23T01:30:00+08:00").timestamp())
DAY = "2026-12-23"


def drama(cid, lang="en", created=1, description="A hidden fortune", status=3, deploy=0):
    return [cid, lang, "Lost", description, "Drama", status, deploy, created]


class CatalogTests(unittest.TestCase):
    @patch.object(c.time, "time", return_value=NOW)
    @patch.object(c, "_query")
    def test_id_only_lookup_preserves_catalog_language_and_id_case(self, query, _):
        query.side_effect = [
            [],
            [drama("Xa", "pt_BR"), drama("Xa", "PT-br"), drama("xa", "en"), drama("bad", "???")],
        ]
        rows = c.discover(NOW - 60, [("Xa", ""), ("bad", ""), ("a b", ""), ("off", "??")])
        self.assertEqual([(r["drama_id"], r["language"]) for r in rows], [("Xa", "pt-br")])
        self.assertIn(c._strings({"Xa", "bad"}), query.call_args.args[0])

    @patch.object(c.time, "time", return_value=NOW)
    @patch.object(c, "_query")
    def test_id_only_conflict_with_older_version_skips_just_that_drama(self, query, _):
        query.side_effect = [
            [drama("mix", "es", created=NOW)],
            [drama("mix", "en"), drama("mix", "es", created=NOW), drama("ok", "de")],
        ]
        with self.assertLogs(c.LOG, "WARNING"):
            rows = c.discover(NOW - 60, [("mix", ""), ("ok", "")])
        self.assertEqual([(r["drama_id"], r["language"]) for r in rows], [("ok", "de")])
        self.assertIn(c._strings({"mix", "ok"}), query.call_args.args[0])

    @patch.object(c.time, "time", return_value=NOW)
    @patch.object(c, "_query")
    def test_incremental_dedup_case_exact_language_and_partial(self, query, _):
        query.side_effect = [
            [
                drama("new", created=NOW),
                drama("new", created=NOW),
                drama("first", created=NOW - 300, status=1, description=None),
            ],
            [drama("aa", "es"), drama("AA"), drama("aa", "en"), drama("AA", "es")],
        ]
        result = c.discover(NOW - 60, [("aa", "ES")])
        self.assertEqual(
            [(r["drama_id"], r["language"]) for r in result], [("aa", "es"), ("new", "en"), ("first", "en")]
        )
        self.assertEqual(result[-1]["description"], "")
        self.assertEqual(result[-1]["priority"], 1)
        self.assertEqual(query.call_count, 2)

    @patch.object(c.time, "time", return_value=NOW)
    @patch.object(c, "_routes", return_value=({1479}, {}))
    @patch.object(c, "_scheduled", return_value={"tomorrow"})
    @patch.object(c, "_query")
    def test_daily_scopes_by_calendar_and_orders_targeted_requests(self, query, *_):
        query.side_effect = [
            [drama("new", created=NOW)],
            [
                drama("tomorrow", status=2, deploy=NOW + 43200),
                drama("used"),
                drama("stale"),
                drama("zero"),
                drama("bad", status=2, deploy=NOW + 200),
            ],
        ]
        rows = c.discover(
            0,
            [],
            {
                DAY: {"used": 0.15, "zero": 0, "bad": 20000},
                "2026-12-17": {"used": 0.2},
                "2026-12-16": {"stale": 42},
            },
        )
        self.assertEqual(
            [(r["drama_id"], r["priority"], r["spend_7d"]) for r in rows],
            [("used", 3, 0.35), ("tomorrow", 3, 0), ("new", 2, 0)],
        )

    @patch.object(c, "_query")
    def test_schedule_resolves_source_and_resource_without_guessing(self, query):
        query.side_effect = [
            [["src", "905,905,90invalid"], [1, "438,438"], [0, "cc"], ["cid", "XX"]],
            [["meta"]],
            [["translated"]],
        ]
        self.assertEqual(c._scheduled({1479}, {}), {"cc", "meta", "translated", "XX"})
        self.assertNotIn("90invalid", str(query.call_args_list))
        self.assertEqual(query.call_count, 3)

    def test_disagreeing_versions_do_not_mix(self):
        rows = [drama("bad"), drama("bad", description="Different premise"), drama("ok")]
        with self.assertLogs(c.LOG, "WARNING"):
            accepted = c._merge(rows, set(), {"bad", "ok"}, {}, 1000, NOW)
        self.assertEqual([r["drama_id"] for r in accepted], ["ok"])

    @patch.object(c, "_query")
    def test_w2a_parent_mapping_and_daily_buckets(self, query):
        query.side_effect = [
            [
                [1479, "Dramawave", 0, ""],
                [3001, "W2aPage[12]", 12, '{"12":"waveads"}'],
                [3002, "W2aPage[12]", 12, '{"12":"waveads"}'],
            ],
            [["Az", "0.20"], ["az", "200.21"]],
            RuntimeError("catalog_query_3024"),
        ]
        with self.assertLogs(c.LOG, "WARNING"):
            result = c.spend([DAY, DAY, "2026-12-22"])
        self.assertEqual(result, {DAY: {"Az": 0.2, "az": 200.21}})
        self.assertEqual(query.call_count, 3)
        sql = query.call_args_list[1].args[0]
        self.assertIn("w2a_page_id IN (12)", sql)
        self.assertIn("platform IN (0,3)", sql)
        self.assertIn("GROUP BY BINARY data_source_id", sql)

    def test_query_boundary_and_inert_ids(self):
        with self.assertRaises(ValueError):
            c._query("DELETE FROM anywhere")
        self.assertNotIn("'", c._strings(["a'/**/b"]))
        with self.assertRaises(ValueError):
            c._report_sql("2026-12-23' OR 1=1", {})

    @patch.object(c, "ENV")
    @patch.object(c.subprocess, "run")
    def test_gate_result_read_only_and_utf8(self, run, env):
        env.read_text.return_value = (
            "ADMIN_MAPPING_MYSQL_HOST=101.32.56.53\nADMIN_MAPPING_MYSQL_PORT=63350\n"
            "ADMIN_MAPPING_MYSQL_PASSWORD=test-only-secret\nADMIN_MAPPING_MYSQL_USER=test-user\n"
        )
        data = json.dumps(["剧名\n次行"], ensure_ascii=False).encode().hex()
        run.side_effect = [
            SimpleNamespace(stdout="0\n", returncode=0),
            SimpleNamespace(stdout="1\n" + data + "\n", returncode=0),
        ]
        with self.assertRaisesRegex(RuntimeError, "read_only_required"):
            c._query("SELECT HEX(JSON_ARRAY(1))")
        self.assertEqual(c._query("SELECT HEX(JSON_ARRAY(1))"), [["剧名\n次行"]])
        self.assertNotIn("test-only-secret", str(run.call_args.args))
        self.assertEqual(run.call_args.args[0][0], "/usr/local/bin/mysql-gated")


if __name__ == "__main__":
    unittest.main()
