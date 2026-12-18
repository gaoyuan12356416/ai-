"""The private wrapper stays immutable. Only its registered public view can go live."""
import hashlib
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import requests

from features.fb_video_publish import links
from features.fb_video_publish.worker import Worker


def response(body, status=200):
    res = requests.Response()
    res.status_code = status
    res.raw = io.BytesIO(body)
    return res


class ManualLinkTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.store = Mock()
        ctx = dict(task_id="a"*32, page_id="12", page_name="Page", material_id="34",
                   material_name="Video", sub_user_id="56", language="ko", drama_name="한글", content_id="Drama_1")
        long_url = links.build_attribution_url(ctx, 7, "2026-12-17T12:00:00Z")
        self.task = dict(ctx, ledger_id=7, short_url=links.short_url(7), long_url=long_url, snapshot_json="{}")
        self.store.claim.return_value = self.task
        self.worker = Worker(self.store, None, None, None, live_enabled=True, short_link_root=self.root)
        http = patch.object(requests.Session, "get", autospec=True)
        self.get = http.start()
        self.addCleanup(http.stop)
        self.public = (b'<link rel="canonical" href="' + links.BASE_URL.encode() +
                       b'?af_c_id=' + b'b'*32 + b'&amp;af_dp=Drama_1">')

    def run_link(self, *replies):
        self.get.side_effect = replies
        self.worker.link_next()
        return self.store.finish_stage.call_args

    def test_remapped_id_and_private_sha_survive_retry(self):
        raw = links._wrapper(self.task["long_url"])
        (self.root / "7.html").write_bytes(raw)
        result = self.run_link(response(self.public), response(self.public))
        self.assertEqual(result.args[2]["sha256"], hashlib.sha256(raw).hexdigest())
        self.assertTrue(result.args[2]["reused"])
        self.assertEqual((self.root / "7.html").read_bytes(), raw)
        self.assertEqual([c.args[1] for c in self.get.call_args_list],
                         ["http://127.0.0.1:18968/s2l/facebook/7.html", links.short_url(7)])
        for call in self.get.call_args_list:
            self.assertFalse(call.args[0].trust_env)
            self.assertFalse(call.kwargs["allow_redirects"])
            self.assertTrue(call.kwargs["stream"])

    def test_same_target_with_foreign_script_or_unregistered_id_is_rejected(self):
        for body in (self.public + b"<script>bad()</script>", self.public.replace(b"b"*32, b"a"*32),
                     links._wrapper(self.task["long_url"]), b"x" * (1024*1024 + 1)):
            result = self.run_link(response(self.public), response(body))
            self.assertEqual(result.kwargs["error"].code, "short_link_public_mismatch")
            self.assertTrue(result.kwargs["retry"])

    def test_invalid_projection_does_not_unlock_even_if_public_matches(self):
        for body in (self.public.replace(b"Drama_1", b"Drama_2"), self.public.replace(b"2310", b"2049"),
                     self.public.replace(b"Drama_1", b"Drama_1&amp;af_channel=56"),
                     self.public * 2, b"", links._wrapper(self.task["long_url"])):
            result = self.run_link(response(body), response(body))
            self.assertEqual(result.kwargs["error"].code, "short_link_public_mismatch")
            self.assertTrue(result.kwargs["retry"])

    def test_transient_read_errors_and_redirects_keep_task_pending(self):
        for replies in ((response(b"", 503),), (requests.Timeout(),),
                        (response(self.public), response(b"", 302)), (response(self.public), requests.Timeout())):
            result = self.run_link(*replies)
            self.assertEqual(result.kwargs["error"].code, "short_link_public_unavailable")
            self.assertTrue(result.kwargs["retry"])

    def test_private_conflict_still_stops_before_public_read(self):
        (self.root / "7.html").write_bytes(b"conflict")
        result = self.run_link()
        self.get.assert_not_called()
        self.assertEqual(result.kwargs["error"].code, "short_link_immutable_conflict")
        self.assertFalse(result.kwargs["retry"])

    def test_mobo_keeps_its_independent_receipt(self):
        self.task.update(snapshot_json='{"moboreels":{"link":{}}}', link_sha256="receipt")
        with patch.object(self.worker, "_moboreels_link", return_value=self.task):
            result = self.run_link()
        self.get.assert_not_called()
        self.assertEqual(result.args[2], {"sha256": "receipt"})
