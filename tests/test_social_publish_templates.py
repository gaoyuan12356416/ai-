import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from features.socialkit_analytics import query, schema
from features.socialkit_analytics.publish_templates import freeze_link_templates
from tests.test_social_analytics import catalog, metric, summarize


class TemplateGroupsTest(unittest.TestCase):
    def test_shared_receipts_and_income_count_once(self):
        post = dict(id="post", kind="post", date="2026-10-19")
        a = catalog(publish_template="facebook:1", publications=[post])
        b = dict(a, publish_template="facebook:2", link_id="another")
        result = summarize([a, b], [metric(cents=123)], group_by=["publish_template"])
        shared = next(r for r in result["all_rows"] if r["publish_template"] == "shared")
        self.assertEqual((123, 1), (shared["revenue_cents"], shared["published_count"]))
        self.assertEqual(2, result["totals"]["links"])

    def test_socialkit_overview_uses_exact_confirmed_short_codes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            day = "2026-10-19"
            manifest = dict(version="v1", database="v1.sqlite3", range_end=day,
                            coverage={t: {day: "complete"} for t in ("effects", "publications")})
            (root / "current.json").write_text(json.dumps(manifest))
            db = sqlite3.connect(root / manifest["database"])
            schema.create_snapshot_schema(db)
            source = sqlite3.connect(":memory:")
            source.row_factory = sqlite3.Row
            source.execute("ATTACH ':memory:' AS socialkit")
            source.execute("""CREATE TABLE socialkit.social_auto_publish_task (
                team_id, short_code, reason, item_success, deleted_at, short_link_mode)""")
            source.executemany("INSERT INTO socialkit.social_auto_publish_task VALUES(1,?,?,?,0,1)", [
                ("Ab", "MANUAL", 1), ("Ab", "MANUAL_PUBLISH", 1), ("Ab", "ADS_MATERIAL", 0),
                ("ab", "DRAMA_CONTINUE", 1), ("ab", "ADS_MATERIAL", 1)])
            class Source:
                def query(self, sql):
                    return source.execute(sql.replace("BINARY short_code", "short_code COLLATE BINARY"))
            freeze_link_templates(db, Source())
            for code, cents in (("Ab", 101), ("ab", 73), ("AB", 29)):
                row = dict.fromkeys(schema.EFFECT_FIELDS, "")
                row.update(schema.empty_common(day), team_id=1, short_code=code, matched=1)
                row.update(dict.fromkeys(schema.EFFECT_METRICS, 0), revenue_cents=cents, creation_source="browser_api")
                db.execute("INSERT INTO effects VALUES(" + ",".join("?" for _ in range(len(row)+1)) + ")",
                           [code] + [row[k] for k in schema.EFFECT_FIELDS])
            db.commit()
            db.close()
            source.close()
            report = query.report(root, dict(start=day, end=day, group_by="publish_template"))
            self.assertEqual({r["publish_template"]: r["revenue_cents"] for r in report["rows"]},
                             {"manual": 101, "shared": 73, "link_browser": 29})
            self.assertEqual(report["totals"]["revenue_cents"], 203)
