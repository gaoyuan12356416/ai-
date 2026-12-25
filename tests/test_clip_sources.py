import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "features"))
from clip_batches.sources import Sources, Fault


class SourceRangeTest(unittest.TestCase):
    def setUp(self):
        self.cat = SimpleNamespace(
            platform=SimpleNamespace(DB_NAME="test"), query=Mock(), dw_table="test.drama"
        )
        self.sources = Sources(self.cat)
        self.cfg = dict(catalog="dramawave", languages=["pt-br"], distribution="each", free_only=True)
        self.row = dict(
            id=41,
            cid="A1",
            title="剧目",
            app="android",
            language="pt",
            country="BR",
            free=5,
            episodes="1,2,3,5,6",
        )

    def preview(self):
        self.cat.query.return_value = [
            self.row,
            dict(self.row, app="ios", free=4, episodes="1,2"),
            dict(self.row, language="en", cid="A2"),
            dict(self.row, id="42"),
        ]
        result = self.sources.preview(self.cfg, "resource", [{"id": "41", "count": 10}])
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["episodes"], [1, 2, 3])
        self.assertEqual(result[0]["count"], 10)
        return dict(result[0], key=result[0]["source_key"])

    def test_dw_auto_resolves_both_ids_and_reports_collisions(self):
        self.cfg.update(style="dw_romance", free_only=False)
        self.cat.query.side_effect = [
            [self.row, dict(self.row, cid="42")],
            [dict(self.row, id="42", cid="A2"), dict(self.row, id="43", cid="A3")],
        ]
        rows = self.sources.preview(self.cfg, "auto", [dict(id=i, count=5) for i in ["A1", "42", "43"]])
        self.assertEqual("A1", rows[0]["content_id"])
        self.assertEqual(0, rows[1]["count"])
        self.assertIn("指定 ID 类型", rows[1]["error"])
        self.assertEqual("A3", rows[2]["content_id"])
        self.assertEqual([1, 2, 3, 5, 6], rows[2]["episodes"])

    def test_frozen_source_survives_order_change_and_intersects_episodes(self):
        target = self.preview()
        self.cat.query.return_value = [
            dict(self.row, app="ios", episodes="1,2,3,4,5,6", free=2),
            dict(self.row, episodes="1,3,4,5"),
        ]
        self.assertEqual(self.sources.verify_range(self.cfg, target), [1])

    def test_frozen_source_cannot_switch_client(self):
        target = self.preview()
        self.cat.query.return_value = [dict(self.row, app="ios")]
        with self.assertRaises(Fault):
            self.sources.verify_range(self.cfg, target)
