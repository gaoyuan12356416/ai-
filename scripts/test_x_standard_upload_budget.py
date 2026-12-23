"""Standard uploads are sized after probing, before the first X operation."""
import hashlib
import json
import os
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from features.pipeline_dispatch.executors import NodeExecutors
from features.x_posts import media_repair as repair
from features.x_posts.service import XPostError


class SizeBudgetTests(unittest.TestCase):
    def setUp(self):
        root = TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.root = Path(root.name)
        self.executor = NodeExecutors({"state_root": root.name, "backend": "gpu"})
        self.cfg = repair.WorkerConfig(
            True, "127.0.0.1", 0, "", (), self.root, "ffmpeg", "ffprobe", "", "", "", "", "", "test")
        self.ctx = Mock()
        self.ctx.job = {}

    def test_full_length_and_separate_budgets_on_the_same_worker(self):
        with patch.object(repair.WorkerConfig, "from_env", return_value=self.cfg), patch.object(repair, "CosObjectStore"):
            ordinary = self.executor._processor("x_repair", x_standard=True)
            premium = self.executor._processor("x_repair")
            self.assertIs(ordinary, self.executor._processor("x_repair", x_standard=True))
            self.assertEqual(ordinary.config.max_source_bytes, premium.config.max_source_bytes)
            self.assertEqual(ordinary.config.max_output_bytes, 512 * 1024**2)
            self.assertEqual(premium.config.max_output_bytes, self.cfg.max_output_bytes)
            for duration in (901.3, 1152.176, 1188.8, 1200):
                info = {"output_duration": duration, "canvas": (720, 1280), "has_audio": True}
                cmd = repair.build_ffmpeg_command(ordinary.config, "src", "dst", info)
                rate = int(cmd[cmd.index("-maxrate")+1].rstrip("k"))
                kbps = rate + repair.DEFAULT_AUDIO_BITRATE_KBPS + repair.OUTPUT_CONTAINER_OVERHEAD_KBPS
                self.assertLess(kbps * 1000 * duration / 8, 512_000_000)
                self.assertNotIn("-t", cmd)
            smaller = replace(self.cfg, max_output_bytes=100_000_000)
            with patch.object(repair.WorkerConfig, "from_env", return_value=smaller):
                other = NodeExecutors({"state_root": str(self.root), "backend": "cpu"})
                self.assertEqual(other._processor("x_repair", x_standard=True).config.max_output_bytes, 100_000_000)

    def preflight(self, size, policy="standard_20m", error=None, output_size=20, overlay=False):
        source = b"v" * size
        req = {"source_url":"https://example.org/v", "identity_mode":"source_to_fingerprint",
               "max_media_bytes": 8 * 1024**3, "max_duration_seconds":1200,
               "repair_request":{"profile":self.cfg.profile, "duration_policy":policy}}
        if overlay:
            req["random_request"] = {"profile":"overlay"}
        probe = {"duration":1100, "width":720, "height":1280}
        raw = {"format":{"duration":"1100"}, "streams":[{"codec_type":"video", "width":720, "height":1280}]}
        result = {"output_sha256":"e"*64, "output_url":"https://example.org/out", "output_size":output_size}
        self.processor = Mock(return_value=SimpleNamespace(config=self.cfg))
        self.render = Mock(return_value=result)
        def source_get(url, path, *args, **kwargs):
            self.assertEqual(kwargs["max_bytes"], req["max_media_bytes"])
            path.write_bytes(source)
        with patch.dict(os.environ, {"PIPELINE_MEDIA_ALLOWED_HOSTS":"example.org"}), \
             patch.object(self.executor, "_x_download_source", side_effect=source_get), \
             patch.object(self.executor, "_download", return_value=self.root / "out"), \
             patch.object(self.executor, "_processor", self.processor), \
             patch.object(self.executor, "_prepare_processor", self.render), \
             patch("subprocess.run", return_value=SimpleNamespace(stdout=json.dumps(raw))), \
             patch("features.x_posts.service.probe_media", side_effect=[error or probe, probe]), \
             patch.object(repair, "STANDARD_UPLOAD_BYTES", 40), \
             patch.object(repair, "CosObjectStore") as store, \
             patch.object(repair.WorkerConfig, "from_env", return_value=self.cfg):
            store.return_value.url.return_value = "https://example.org/source"
            return self.executor.x_preflight(req, self.ctx)

    def test_codec_or_size_alone_uses_one_repair_with_original_identity(self):
        for size, code in ((35,"invalid_media_codec"), (23,"invalid_media_dimensions"), (41,None)):
            result = self.preflight(size, error=XPostError(code,"unsupported",422) if code else None)
            self.processor.assert_called_once_with("x_repair", x_standard=True)
            self.render.assert_called_once()
            self.assertEqual(result["repair_request"]["trigger_code"], code or "x_post_video_too_large")
            self.assertEqual(result["source_sha256"], hashlib.sha256(b"v"*size).hexdigest())
            self.assertEqual(result["artifact"]["size"], 20)
            self.assertEqual(result["artifact"]["duration_seconds"], 1100)
        self.ctx.operation.assert_not_called()

    def test_within_limit_and_premium_pass_through(self):
        for size, policy in ((40, "standard_20m"), (50, "premium")):
            result = self.preflight(size, policy)
            self.assertEqual(result["artifact"]["profile"], "source")
            self.render.assert_not_called()

    def test_overlay_uses_one_final_render_without_extra_size_transcode(self):
        self.preflight(45, overlay=True)
        self.processor.assert_called_once_with("x_random", "overlay", x_standard=True)
        self.render.assert_called_once()

    def test_no_implicit_trim_or_oversized_recovered_output(self):
        with self.assertRaises(XPostError) as caught:
            self.preflight(41, error=XPostError("x_long_video_requires_premium","too long",422))
        self.assertEqual(caught.exception.code, "x_long_video_requires_premium")
        self.render.assert_not_called()
        with self.assertRaises(XPostError) as caught:
            self.preflight(41, output_size=45)
        self.assertEqual(caught.exception.code, "x_post_video_too_large")
        self.ctx.checkpoint.assert_not_called()
        self.ctx.operation.assert_not_called()


if __name__ == "__main__":
    unittest.main()
