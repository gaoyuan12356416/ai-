from pathlib import Path
import runpy
import sys
import unittest
from unittest.mock import Mock, patch
import types

fn = runpy.run_path(str(Path(__file__).resolve().parents[1] /
                    "ops/gpu-service-migration-20260828/tt/ffmpeg_adapter.py"))["yield_to_editor"]


class YieldTest(unittest.TestCase):
    def test_probe_and_copy_and_no_editor(self):
        with patch("time.sleep") as wait:
            fn(["-c:v", "copy"], __file__)
            fn(["-version"], __file__)
            fn(["-c:v", "hevc_nvenc"], __file__ + ".missing")
            wait.assert_not_called()

    def test_contended_only_until_encoder_release_or_budget(self):
        lock = Mock(side_effect=[BlockingIOError(), None, BlockingIOError()])
        mod = types.SimpleNamespace(lockf=lock, LOCK_SH=1, LOCK_NB=4)
        with patch.dict(sys.modules,fcntl=mod), patch("time.sleep") as wait:
            fn(["-c:v", "hevc_nvenc"], __file__)
            self.assertEqual(wait.call_count,1)
            with patch("time.monotonic",side_effect=[0,0,11]):
                fn(["-c:v", "h264_nvenc"], __file__)
            self.assertEqual(wait.call_count,2)
