import hashlib
import itertools
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

import requests

from features.moboreels_library import material_download as files


URL = "https://asset-video.cdreader.com/a.mp4?sign=not-for-the-ledger"
ITEM = {"run": {"id": "run1", "story_id": "210046322", "lang_id": 3, "institution": "test"},
        "asset": {"id": "u1", "name": "../example.mp4", "guid": "v1", "asset_id": "1234"}}
DATA = b"one" * 22000


class Reply:
    def __init__(self, content=b"", *, status=200, start=None, length=None, etag="", interrupt=False):
        self.status_code = status if start is None else 206
        self.headers = {"Content-Length": str(length if length is not None else len(content))}
        if start is not None:
            self.headers["Content-Range"] = f"bytes {start}-{start+len(content)-1}/{start+len(content)}"
        if etag:
            self.headers["ETag"] = etag
        self.data, self.interrupt = content, interrupt

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def iter_content(self, _chunk_size):
        for offset in range(0, len(self.data), 2000):
            yield self.data[offset:offset+2000]
        if self.interrupt:
            raise requests.ConnectionError(URL)


class MaterialDownloadTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.resolve = Mock(return_value=URL)
        self.progress = Mock()
        self.stopping = Mock(return_value=False)
        self.session = requests.Session()
        for p in (patch.object(files.requests, "Session", return_value=self.session),
                  patch.object(files.time, "sleep")):
            p.start()
            self.addCleanup(p.stop)
        self.session.get = Mock()
        probe = patch.object(files, "_probe")
        self.probe = probe.start()
        self.addCleanup(probe.stop)

    def fetch(self, *responses, item=ITEM):
        self.session.get.side_effect = responses
        return files.download(self.root, item, self.resolve, self.progress, self.stopping)

    def test_verified_reuse_after_upload_failure_and_scoped_cleanup(self):
        path, sha, size = self.fetch(Reply(DATA))
        self.assertEqual((path.read_bytes(), sha, size), (DATA, hashlib.sha256(DATA).hexdigest(), len(DATA)))
        self.assertEqual(path.parent, self.root / "downloads")
        self.assertFalse(self.session.trust_env)
        args = self.session.get.call_args.kwargs
        self.assertTrue(args["stream"])
        self.assertFalse(args["allow_redirects"])
        self.assertEqual(self.progress.call_args.args, (len(DATA), len(DATA)))
        self.assertNotIn("not-for-the-ledger", path.with_suffix(".json").read_text())
        again = dict(ITEM, run=dict(ITEM["run"], id="run2"))
        self.assertEqual((path, sha, size), self.fetch(item=again))
        self.resolve.assert_called_once()
        self.probe.assert_called_once()
        self.assertEqual(self.session.get.call_count, 1)
        other = dict(ITEM, asset=dict(ITEM["asset"], guid="v2"))
        another, _, _ = self.fetch(Reply(b"another"), item=other)
        files.cleanup(self.root, ITEM)
        files.cleanup(self.root, ITEM)
        self.assertFalse(path.exists())
        self.assertFalse(path.with_suffix(".json").exists())
        self.assertTrue(another.exists())

    def test_interrupt_persists_prefix_and_resumes_across_runs(self):
        part = files._target(self.root, ITEM).with_suffix(".part")
        # The callback observes bytes already flushed to disk during slow transfers.
        self.stopping.side_effect = lambda: part.exists() and part.stat().st_size >= 12000
        with patch.object(files.time, "monotonic", side_effect=itertools.count(0, 0.5)), self.assertRaises(InterruptedError):
            self.fetch(Reply(DATA, etag='"version"'))
        n = part.stat().st_size
        self.assertEqual(n, 12000)
        self.assertEqual([c.args[0] for c in self.progress.call_args_list], [0, 6000, 12000])
        self.stopping.side_effect = None
        start = n - 4096
        path, _, _ = self.fetch(Reply(DATA[start:], start=start, etag='"version"'),
                                item=dict(ITEM, run=dict(ITEM["run"], id="run2")))
        self.assertEqual(path.read_bytes(), DATA)
        headers = self.session.get.call_args.kwargs["headers"]
        self.assertEqual(headers["Range"], f"bytes={start}-")
        self.assertEqual(headers["If-Range"], '"version"')

    def test_refresh_expired_then_network_interruption_then_overlap_without_etag(self):
        self.resolve.side_effect = [URL, URL+"2", URL+"3"]
        start = 12000 - 4096
        path, _, _ = self.fetch(Reply(status=403), Reply(DATA[:12000], length=len(DATA), interrupt=True),
                                Reply(DATA[start:], start=start))
        self.assertEqual(path.read_bytes(), DATA)
        self.assertEqual(self.session.get.call_count, 3)
        self.assertEqual(self.session.get.call_args.args[0], URL+"2")
        self.assertEqual(self.resolve.call_count, 2)
        self.assertEqual(self.session.get.call_args.kwargs["headers"]["Range"], f"bytes={start}-")

    def test_ignored_range_is_replaced_not_appended(self):
        path, _, _ = self.fetch(Reply(DATA[:12000], length=len(DATA)), Reply(b"entire new video"))
        self.assertEqual(path.read_bytes(), b"entire new video")

    def test_changed_etag_overlap_and_length_restart(self):
        start = 12000-4096
        for second in (Reply(DATA[start:], start=start, etag='"v2"'),
                       Reply(b"x"*len(DATA[start:]), start=start),
                       Reply(DATA[start:-10], start=start)):
            path, _, _ = self.fetch(Reply(DATA[:12000], length=len(DATA), etag='"v1"'), second, Reply(b"changed"))
            self.assertEqual(path.read_bytes(), b"changed")
            self.assertNotIn("Range", self.session.get.call_args.kwargs["headers"])
            files.cleanup(self.root, ITEM)

    def test_unsafe_address_no_network_and_no_redirect(self):
        for u in ("http://asset-video.cdreader.com/a", "https://asset-video.cdreader.com.evil/a",
                  "https://evil@asset-video.cdreader.com/a", "https://asset-video.cdreader.com:444/a",
                  "https://evil\\@asset-video.cdreader.com/a", "https://[bad/a"):
            self.resolve.return_value = u
            with self.assertRaises(files.DownloadError):
                self.fetch()
        self.session.get.assert_not_called()
        self.resolve.return_value = URL
        with self.assertRaises(files.DownloadError):
            self.fetch(Reply(status=302))
        self.assertFalse(self.session.get.call_args.kwargs["allow_redirects"])
        self.assertEqual(self.session.get.call_count, 1)

    def test_no_infinite_retry_no_url_in_errors(self):
        with self.assertRaises(files.DownloadError) as error:
            self.fetch(*[requests.Timeout(URL) for _ in range(3)])
        self.assertNotIn("sign", str(error.exception))
        self.resolve.assert_called_once()
        self.probe.assert_not_called()

    def test_cdn_retry_after_does_not_request_another_link(self):
        r = Reply(status=429)
        r.headers['Retry-After'] = '215'
        with self.assertRaises(files.RateLimited) as error:
            self.fetch(r)
        self.assertEqual(error.exception.delay, 215)
        self.assertEqual(self.session.get.call_count, 1)
        self.resolve.assert_called_once()

    def test_stop_before_resolution_and_bad_cache(self):
        self.stopping.return_value = True
        with self.assertRaises(InterruptedError):
            self.fetch()
        self.resolve.assert_not_called()
        self.stopping.return_value = False
        path, _, _ = self.fetch(Reply(DATA))
        path.write_bytes(b"x"*len(DATA))
        self.fetch(Reply(DATA))
        self.assertEqual(self.session.get.call_count, 2)
        self.assertEqual(path.read_bytes(), DATA)


@unittest.skipUnless(shutil.which("ffprobe") and shutil.which("ffmpeg"), "ffmpeg tools required")
class ProbeTest(unittest.TestCase):
    def test_real_mp4_and_error_response(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "sample.part"
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=blue:size=64x64:rate=5",
                            "-t", "1", "-c:v", "mpeg4", "-f", "mp4", str(path)], check=True)
            files._probe(path)
            path.write_bytes(b"<html>expired</html>")
            with self.assertRaises(files.DownloadError):
                files._probe(path)
            self.assertFalse(path.exists())


if __name__ == "__main__":
    unittest.main()
