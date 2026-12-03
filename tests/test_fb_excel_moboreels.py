"""Import Moboreels through the real Excel/service/store path; no remote writes."""
import copy
import io
import json
import unittest
from pathlib import Path
from unittest.mock import patch

from openpyxl import load_workbook
from features.fb_video_publish.excel import HEADERS, read_workbook
from tests import test_fb_excel_episode as fixture


def row(mid="22", product="Moboreels", caption="Watch {{m_url}}", mode=""):
    value = fixture.row(mid, caption=caption, mode=mode)
    value[0] = product
    return value


class MoboreelsExcelTests(unittest.TestCase):
    setUp = fixture.EpisodeTests.setUp
    preview = fixture.EpisodeTests.preview
    submit = fixture.EpisodeTests.submit
    tasks = fixture.EpisodeTests.tasks

    def sources_for_mixed_import(self):
        materials = {
            "21": dict(material_id="21", content_id="drama2", material_name="DW video", source_app_id=1479,
                       source_product="Dramawave", language="en", video_duration="15",
                       media_url="https://socialkit-cdn.yingliang.tech/dw.mp4"),
            "22": dict(material_id="22", content_id="mobo-story", material_name="Mobo video", source_app_id=0,
                       source_product="Moboreels", language="en", video_duration="15",
                       media_url="https://socialkit-cdn.yingliang.tech/mobo.mp4"),
        }
        self.sources._select = lambda extra, ids, *args, **kw: [copy.deepcopy(materials[mid]) for mid in ids if mid in materials]
        lookup = patch("features.moboreels_library.macro_client.lookup_story",
                       return_value=dict(story_id="mobo-story", story_name="Mobo drama", introduce="Story", lang_id=3))
        lookup.start()
        self.addCleanup(lookup.stop)

    def test_products_case_insensitive_and_errors_remain_row_local(self):
        _, rows, errors, total = read_workbook("test.xlsx", fixture.workbook([
            row(product=" moboreels "), row(product="MOBOREELS"), row(product="Dramawave"),
            row(product="Other"), row(product="")]))
        self.assertEqual((total, len(rows), len(errors)), (5, 3, 2))
        self.assertEqual([e["code"] for e in errors], ["product_not_supported"] * 2)

    def test_mixed_preview_and_submit_preserve_product_link_and_idempotency(self):
        self.sources_for_mixed_import()
        with patch("features.fb_video_publish.moboreels.resolve") as promotion:
            preview = self.preview([fixture.row("21"), row(mode="随机模板"), fixture.row(fixture.EPISODE)])
            self.assertEqual(preview["summary"], dict(total=3, valid=3, skipped=0))
            self.assertEqual(self.tasks(), [])
            first = self.submit(preview)
            again = self.submit(preview)
            self.assertEqual(first["batch_id"], again["batch_id"])
            self.assertTrue(again["idempotent"])
            promotion.assert_not_called()
        tasks = {t["material_id"]: t for t in self.tasks()}
        mobo = tasks["22"]
        frozen = json.loads(mobo["snapshot_json"])
        self.assertEqual(frozen["material"]["source_product"], "Moboreels")
        self.assertEqual(frozen["moboreels"]["creator"]["user_id"], self.actor["user_id"])
        self.assertEqual(frozen["moboreels"]["caption_template"], "Watch {{m_url}}")
        self.assertEqual((mobo["short_url"], mobo["long_url"], mobo["processing_mode"]), ("", "", "random_overlay"))
        self.assertIn("/2310/view", tasks["21"]["long_url"])
        self.assertEqual(json.loads(tasks[fixture.EPISODE]["snapshot_json"])["material"]["source_kind"], "episode")

    def test_missing_mobo_material_does_not_block_dramawave(self):
        self.sources_for_mixed_import()
        preview = self.preview([row(mid="999"), fixture.row("21")])
        self.assertEqual(preview["summary"], dict(total=2, valid=1, skipped=1))
        self.assertEqual(preview["items"][0]["material_id"], "21")

    def test_moboreels_link_is_prepared_from_frozen_creator(self):
        from features.fb_video_publish.worker import Worker
        from types import SimpleNamespace
        self.sources_for_mixed_import()
        self.submit(self.preview([row()]))
        receipt = dict(status="succeeded", story_id="mobo-story",
                       short_url="https://ai.yingliangads.com/m/testmobo123",
                       target_url="https://mobo.example.test/promotion")
        worker = Worker(self.store, SimpleNamespace(), None, SimpleNamespace(), sources=self.sources, live_enabled=True)
        with patch("features.fb_video_publish.moboreels.resolve", return_value=receipt) as promotion, \
             patch("features.moboreels_library.macro_client.assert_publishable", return_value=None, create=True):
            worker.link_next()
        task, = self.tasks()
        self.assertEqual(task["link_state"], "ready")
        self.assertEqual(task["short_url"], receipt["short_url"])
        self.assertEqual(task["caption"], "Watch " + receipt["short_url"])
        self.assertEqual(promotion.call_args.args[0]["user_id"], self.actor["user_id"])
        self.assertEqual(json.loads(task["snapshot_json"])["moboreels"]["link"], receipt)

    def test_download_template_headers_and_dropdown(self):
        raw = (Path(__file__).resolve().parents[1] / "static/fb-excel-template.xlsx").read_bytes()
        book = load_workbook(io.BytesIO(raw))
        self.addCleanup(book.close)
        self.assertEqual(tuple(cell.value for cell in book.active[1]), HEADERS)
        validation = next(v for v in book.active.data_validations.dataValidation if str(v.sqref) == "A2:A201")
        self.assertEqual(validation.formula1, '"Dramawave,Moboreels"')
        self.assertIn("Moboreels", validation.error)
        self.assertEqual(book.active["B2"].number_format, "@")
        self.assertEqual(book.active["E2"].number_format, "@")


if __name__ == "__main__":
    unittest.main()
