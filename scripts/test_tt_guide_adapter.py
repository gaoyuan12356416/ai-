"""Run the direct-outro argument validator against both real worker command builders."""
from pathlib import Path
import runpy
import sys
from types import SimpleNamespace
import unittest

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root))
from features.tt_gpu import worker

adapter = runpy.run_path(str(root / "ops/gpu-service-migration-20260828/tt/ffmpeg_adapter.py"))
check = adapter["adapt_arguments"]
cfg = SimpleNamespace(ffmpeg_bin="ffmpeg", video_encoder="hevc_nvenc",
                      font_file=Path("/data/tt-post-gpu/assets/DejaVuSans-Bold.ttf"))
job = "/data/tt-post-publisher/direct-outro-work/jobs/approved-test/"


class GuideAdapterTests(unittest.TestCase):
    def build(self, guide, seconds=180, audio=True, stop=15):
        return worker.build_code_guide_command(
            cfg, job+"source.mp4", job+"prepared.mp4", seconds, audio, guide, stop,
        )[1:]

    def test_guide_vectors_roundtrip(self):
        for seconds in (.5, 4.1, 10, 12.166667, 180, 579.966667, 580):
            for audio in (False, True):
                for style in ({}, {"style": "cinema-v1"}):
                    for handle in ("", "example.01_"):
                        args = self.build(dict(code="0W4S", handle=handle, **style), seconds, audio, 28)
                        self.assertEqual(check(args), args)

    def test_other_paths_and_probes(self):
        for args in (["-v", "error", "-i", job+"source.mp4", "-f", "null", "-"],
                     ["-i", "elsewhere.mp4", "-filter_complex", "null"]):
            self.assertEqual(check(args), args)

    def test_invalid_vectors_rejected(self):
        for style in ({}, {"style": "cinema-v1"}):
            args = self.build(dict(code="0W4S", handle="demo", **style))
            for index, value in [(6, "581.000000"), (8, job+"changed.mp4"),
                                 (10, "/tmp/test.mp4"), (-1, job+"other.mp4"),
                                 (args.index("-filter_complex")+1, "null"),
                                 (args.index("-r")+1, "60")]:
                bad = list(args)
                bad[index] = value
                with self.assertRaises(ValueError):
                    check(bad)
            with self.assertRaises(ValueError):
                check([*args, job+"prepared.mp4"])


if __name__ == "__main__":
    unittest.main()
