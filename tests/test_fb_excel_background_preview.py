import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from features.fb_video_publish.excel import ExcelService, DomainError


class BackgroundPreviewTest(unittest.TestCase):
    def test_slow_preview_uses_one_job_and_keeps_results_private(self):
        api = SimpleNamespace(store=None, sources=None, excel_enabled=True, _keys=Mock())
        excel = ExcelService(api)
        release = threading.Event()
        self.addCleanup(excel._preview_workers.shutdown)
        self.addCleanup(release.set)
        def slow(*args):
            release.wait(10)
            return {"ok": True, "items": []}
        excel.preview = Mock(side_effect=slow)
        actor = {"user_id": "1"}
        poll = {"operation_id": "a" * 32, "background": True}
        upload = dict(poll, filename="sample.xlsx", content_base64="YQ==")
        for _ in range(2):
            self.assertTrue(excel.handle("POST", "/preview", actor, upload)["preview_pending"])
        with self.assertRaises(DomainError) as err:
            excel.handle("POST", "/preview", {"user_id": "2"}, poll)
        self.assertEqual(err.exception.code, "preview_not_found")
        with self.assertRaises(DomainError) as err:
            excel.handle("POST", "/preview", actor, dict(upload, content_base64="Yg=="))
        self.assertEqual(err.exception.code, "operation_conflict")
        release.set()
        self.assertEqual(excel.handle("POST", "/preview", actor, poll), {"ok": True, "items": []})
        excel.preview.assert_called_once()
