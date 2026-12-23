"""End-to-end guide boundary checks with synthetic video. No network or upload."""
from pathlib import Path
import importlib.util
import os
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
spec = importlib.util.spec_from_file_location("guide", ROOT/"features/pipeline_dispatch/youtube_production.py")
guide = importlib.util.module_from_spec(spec)
try:
    spec.loader.exec_module(guide)
except ModuleNotFoundError as exc:
    # The standalone guide release omits the host's process supervisor.
    if exc.name not in ("features.fb_gpu", "features.fb_gpu.render_process"):
        raise
    from types import ModuleType
    stub = ModuleType("features.fb_gpu.render_process")

    def run(command, *, progress_check, **_):
        progress_check()
        subprocess.run(command, capture_output=True, check=True, timeout=120)
        progress_check()
    stub.run_render = run
    with patch.dict(sys.modules, {"features.fb_gpu.render_process": stub}):
        spec.loader.exec_module(guide)


FF = os.environ.get("PIPELINE_FFMPEG_BIN", "ffmpeg")
PROBE = os.environ.get("PIPELINE_FFPROBE_BIN", "ffprobe")


class Guide(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def sample(self, rate, size, secs, audio, depth, delay=False):
        path = self.root/"video.mp4"
        args = [FF, "-v", "error", "-nostdin", "-y"]
        if delay:
            args += ["-itsoffset", "0.033"]
        args += ["-f", "lavfi", "-i",
                f"color=c=black:s={size}:r={rate}:d={secs}"]
        if audio:
            args += ["-f", "lavfi", "-i", f"sine=frequency=840:sample_rate=48000:duration={secs}", "-c:a", "aac"]
        args += ["-fps_mode", "passthrough", "-c:v", "libx264", "-threads", "2", "-g", "61" if delay else "60", "-bf", str(depth), "-pix_fmt", "yuv420p", str(path)]
        subprocess.run(args, check=True, capture_output=True, timeout=90)
        return path, guide._probe(PROBE, path)

    def inspect(self, rate, size, secs, audio=True, depth=3, fallback=False, delay=False):
        path, info = self.sample(rate, size, secs, audio, depth, delay)
        stream = info["streams"][0]
        lease = []
        out, receipt = guide.render(path, info, "en", "cpu", lambda:lease.append(1))
        result = guide._probe(PROBE, out)
        if delay:
            self.assertEqual(stream["start_pts"], 507)
            self.assertEqual(result["streams"][0]["start_pts"], 507)
            self.assertEqual(result["streams"][1]["start_pts"], 0)
        expected = "avc1" if fallback else "avc3"
        self.assertEqual(result["streams"][0]["codec_tag_string"],expected)
        self.assertEqual(receipt["size"],out.stat().st_size)
        self.assertTrue(lease)
        if audio:
            def audio_hash(f):
                return subprocess.check_output([FF, "-v", "error", "-i", str(f), "-map", "0:a",
                                               "-c", "copy", "-f", "streamhash", "-"])
            self.assertEqual(audio_hash(out), audio_hash(path))
        n = int(stream["nb_frames"])
        movie = subprocess.check_output([FF,"-v","error","-xerror","-threads","2","-i",str(out),
                                        "-an","-vf","scale=90:90","-fps_mode","passthrough",
                                        "-pix_fmt","gray","-f","rawvideo","-"])
        self.assertEqual(len(movie),n*8100)
        first = n-rate*10
        self.assertLess(max(movie[:first*8100]),12)
        self.assertTrue(all(max(movie[i:i+8100])>80 for i in range(first*8100,len(movie),8100)))
        self.assertEqual({p.name for p in self.root.iterdir()},{"video.mp4","comment-guide.mp4"})

    def test_vertical_b_frames_audio(self):
        self.inspect(30, "360x640", 46)

    def test_delayed_video_with_zero_based_audio(self):
        self.inspect(30, "360x640", 46, delay=True)

    def test_wide_no_audio_no_b_frames(self):
        self.inspect(24, "640x360", 42, audio=False, depth=0)

    def test_short_full_encode(self):
        self.inspect(24, "360x640", 12, fallback=True)

    def test_bad_splice_falls_back(self):
        with patch.object(guide, "_join_tail", side_effect=ValueError("boundary")):
            self.inspect(24, "360x640", 41, fallback=True)

    def test_lease_loss_propagates(self):
        class LeaseLost(RuntimeError):
            pass
        source, info = self.sample(24, "320x180", 40, False, 0)
        with patch.object(guide, "_join_tail", side_effect=LeaseLost), patch.object(guide, "run_render") as runner:
            with self.assertRaises(LeaseLost):
                guide.render(source, info, "en", "cpu", lambda:None)
            runner.assert_not_called()

    def test_unsafe_source_uses_original_renderer(self):
        source, info = self.sample(24, "320x180", 40, False, 0)
        original=info["streams"][0]
        for change in ({"codec_name":"hevc"},{"start_time":"1.000"},{"avg_frame_rate":"30000/1001"},
                       {"side_data_list":[{"rotation":90}]}):
            self.assertIsNone(guide._splice(PROBE,source,{**original,**change},40))


if __name__ == "__main__":
    unittest.main()
