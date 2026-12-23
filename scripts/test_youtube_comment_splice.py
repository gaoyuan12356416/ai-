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

    def sample(self, rate, size, secs, audio, depth, delay=False, early_audio=False, gaps=()):
        path = self.root/"video.mp4"
        args = [FF, "-v", "error", "-nostdin", "-y"]
        if delay:
            args += ["-itsoffset", "0.033"]
        args += ["-f", "lavfi", "-i",
                f"color=c=black:s={size}:r={rate}:d={secs}"]
        if audio:
            hz = 44100 if early_audio else 48000
            args += ["-f", "lavfi", "-i", f"sine=frequency=840:sample_rate={hz}:duration={secs}", "-c:a", "aac"]
        if early_audio:
            # Put AAC packets physically ahead of video without changing PTS.
            args += ["-audio_preload", "1200000"]
            if not delay:
                args += ["-video_track_timescale", str(rate)]
        if gaps:
            skip = "+".join(f"eq(n,{frame})" for frame in gaps)
            args += ["-vf", f"select='not({skip})'"]
        args += ["-fps_mode", "passthrough", "-c:v", "libx264", "-threads", "2", "-g", "61" if delay else "60", "-bf", str(depth), "-pix_fmt", "yuv420p", str(path)]
        subprocess.run(args, check=True, capture_output=True, timeout=90)
        return path, guide._probe(PROBE, path)

    def inspect(self, rate, size, secs, audio=True, depth=3, fallback=False, delay=False, early_audio=False, gaps=(), backend="cpu"):
        path, info = self.sample(rate, size, secs, audio, depth, delay, early_audio, gaps)
        stream = info["streams"][0]
        lease = []
        out, receipt = guide.render(path, info, "en", backend, lambda:lease.append(1))
        result = guide._probe(PROBE, out)
        if delay:
            self.assertEqual(stream["start_pts"], 507)
            self.assertEqual(result["streams"][0]["start_pts"], 507)
            self.assertEqual(result["streams"][1]["start_pts"], 0)
        expected = "avc1" if fallback else "avc3"
        self.assertEqual(result["streams"][0]["codec_tag_string"],expected)
        if gaps and not fallback:
            self.assertNotEqual(stream["avg_frame_rate"],stream["r_frame_rate"])
            before, after = guide._video_times(PROBE,path), guide._video_times(PROBE,out)
            self.assertEqual([t[1] for t in before], [t[1] for t in after])
            self.assertEqual(sorted(t[0] for t in before), sorted(t[0] for t in after))
            split = guide._splice(PROBE,path,stream,float(stream["duration"]))
            self.assertEqual(split.prefix_frames+len(gaps),(split.pts-int(stream["start_pts"]))//split.step)
            self.assertEqual(before[:split.prefix_frames],after[:split.prefix_frames])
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
        with patch.object(guide, "run_render", wraps=guide.run_render) as render:
            self.inspect(30, "360x640", 46)
        self.assertFalse(any("-frames:v" in c.args[0] for c in render.call_args_list))

    def test_early_audio_cannot_truncate_the_video_prefix(self):
        with patch.object(guide, "run_render", wraps=guide.run_render) as render:
            self.inspect(30, "360x640", 46, depth=1, early_audio=True)
        copies = [c.args[0] for c in render.call_args_list if "-frames:v" in c.args[0]]
        self.assertEqual(len(copies), 1)
        self.assertEqual(copies[0][copies[0].index("-c:v")+1], "copy")
        self.assertEqual(copies[0][copies[0].index("-map")+1], "0:v:0")

    def test_early_audio_with_delayed_first_video_frame(self):
        self.inspect(30, "360x640", 46, delay=True, early_audio=True)

    def test_two_gaps_in_delayed_prefix_keep_timeline(self):
        self.inspect(30, "360x640", 46, delay=True, gaps=(219,610))

    def test_one_gap_and_early_audio_copy_actual_packet_count(self):
        with patch.object(guide,"run_render",wraps=guide.run_render) as run:
            self.inspect(30, "360x640", 46, depth=1, early_audio=True, gaps=(317,))
        self.assertTrue(any("-frames:v" in c.args[0] for c in run.call_args_list))

    def test_gap_in_encoded_tail_and_nonuniform_prefix_use_full_encode(self):
        for gaps in ((1257,), (189,190), (180,261,533)):
            with self.subTest(gaps=gaps):
                path, info = self.sample(30,"320x180",46,True,2,gaps=gaps)
                with patch.object(guide,"_join_tail",side_effect=AssertionError("unsafe splice")):
                    out,_ = guide.render(path,info,"en","cpu",lambda:None)
                self.assertEqual(guide._probe(PROBE,out)["streams"][0]["codec_tag_string"],"avc1")

    def test_changed_prefix_timestamps_force_full_encode(self):
        read = guide._video_times
        checked = []

        def move_gap(probe, path):
            times = read(probe,path)
            if path.name=="comment-guide.mp4":
                checked.append(True)
                pts, dts = times[42]
                times[42] = (pts+1,dts)
            return times

        with patch.object(guide,"_video_times",side_effect=move_gap):
            self.inspect(30,"360x640",46,depth=2,gaps=(317,),fallback=True)
        self.assertEqual(checked,[True])

    def test_truncated_video_only_prefix_still_falls_back(self):
        run = guide.run_render
        shortened = []

        def lose_one_frame(cmd, **kwargs):
            if "-frames:v" in cmd:
                cmd = cmd.copy()
                index = cmd.index("-frames:v") + 1
                cmd[index] = str(int(cmd[index])-1)
                shortened.append(True)
            return run(cmd, **kwargs)

        with patch.object(guide, "run_render", side_effect=lose_one_frame):
            self.inspect(30, "360x640", 46, depth=1, early_audio=True, fallback=True)
        self.assertEqual(shortened, [True])


    def test_delayed_video_with_zero_based_audio(self):
        self.inspect(30, "360x640", 46, delay=True)

    def test_wide_no_audio_no_b_frames(self):
        self.inspect(24, "640x360", 42, audio=False, depth=0)

    def test_short_full_encode(self):
        self.inspect(24, "360x640", 12, fallback=True)

    def test_bad_splice_falls_back(self):
        with patch.object(guide, "_join_tail", side_effect=ValueError("boundary")):
            self.inspect(24, "360x640", 41, fallback=True)

    def test_gpu_lease_lost_before_fallback(self):
        class Lost(RuntimeError):
            pass
        source, info = self.sample(30,"360x640",46,True,1)
        def claim():
            if join.called:
                raise Lost()
        with patch.object(guide,"_join_tail",side_effect=ValueError("guide boundary changed")) as join, \
                patch.object(guide,"run_render") as runner:
            with self.assertRaises(Lost):
                guide.render(source,info,"en","gpu",claim)
            runner.assert_not_called()

    def test_gpu_rejected_candidate_reuses_original_nvenc_command(self):
        source, info = self.sample(30,"360x640",46,True,3,delay=True)
        self.assertEqual(info["streams"][0]["has_b_frames"],2)
        calls = []
        def reject(cmd, **kwargs):
            calls.append(cmd)
            if "-ss" in cmd:
                raise subprocess.CalledProcessError(1,cmd)
            raise RuntimeError("stop at full command")
        with patch.object(guide,"run_render",side_effect=reject):
            with self.assertRaisesRegex(RuntimeError,"stop at full command"):
                guide.render(source,info,"en","gpu",lambda:None)
        self.assertEqual(len(calls),2)
        tail, full = calls
        self.assertIn("-ss",tail)
        self.assertEqual(tail[tail.index("-bf")+1],"2")
        self.assertEqual(tail[tail.index("-b_ref_mode")+1],"middle")
        self.assertNotIn("-b_ref_mode",full)
        self.assertNotIn("-ss",full)
        self.assertNotIn("-an",full)
        self.assertIn("0:a?",full)
        self.assertNotIn("-bf",full)
        for cmd in calls:
            self.assertIn("h264_nvenc",cmd)
            self.assertNotIn("libx264",cmd)

    @unittest.skipUnless(os.environ.get("TEST_GUIDE_NVENC")=="1","requires an NVENC host")
    def test_nvenc_two_frame_reorder_and_delayed_start(self):
        self.inspect(30,"360x640",46,delay=True,gaps=(219,),backend="gpu")

    @unittest.skipUnless(os.environ.get("TEST_GUIDE_NVENC")=="1","requires an NVENC host")
    def test_nvenc_fast_and_verified_full_fallback(self):
        with patch.object(guide,"run_render",wraps=guide.run_render) as runner:
            self.inspect(30,"360x640",46,depth=1,early_audio=True,backend="gpu")
            with patch.object(guide,"_check_tracks",side_effect=ValueError("guide track timing")):
                self.inspect(30,"360x640",46,depth=1,early_audio=True,backend="gpu",fallback=True)
        encodes = [call.args[0] for call in runner.call_args_list if "-filter_complex" in call.args[0]]
        self.assertEqual(["-ss" in cmd for cmd in encodes],[True,True,False])
        self.assertTrue(all("h264_nvenc" in cmd for cmd in encodes))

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
