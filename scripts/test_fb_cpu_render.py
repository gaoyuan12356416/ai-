"""Regressions for CPU-only Facebook layer reuse and FFmpeg option groups."""
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from features.fb_gpu.prepare_worker import build_command, LEGACY
from features.pipeline_dispatch.executors import cpu_thread_command


class CpuLayers(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.image = Path(folder.name) / "static.png"
        Image.new("RGBA", (4, 4)).save(self.image)
        self.assets = dict(tint=self.image, border=self.image, opacity_video="opacity.webm", corners="corners.webm")
        self.recipe = dict(rotation_millidegrees=60, scale_bp=10010, tint_opacity_bp=450,
                           source_overlay=dict(version=1, scale_bp=11500, opacity_bp=370))

    def build(self, cpu=True, audio=True):
        config = SimpleNamespace(ffmpeg="ffmpeg", video_encoder="libx264" if cpu else "h264_nvenc",
                                 compositor_backend=LEGACY, profile="fb-post-random-overlay-libx264-480x854-v1")
        cmd = build_command(config, "in.mp4", "out.mp4", dict(duration=15.8, has_audio=audio), self.recipe, self.assets)
        return cmd, cmd[cmd.index("-filter_complex") + 1]

    def test_cpu_stills_and_thread_groups(self):
        cmd, graph = self.build()
        self.assertNotIn("-loop", cmd)
        self.assertEqual(cmd.count("-stream_loop"), 2)
        self.assertEqual(graph.count("shortest=0:eof_action=repeat"), 2)
        self.assertEqual(graph.count("force_original_aspect_ratio=increase"), 1)
        self.assertIn("split=2[back][sourceraw]", graph)
        self.assertIn("sourceghost", graph)
        self.assertEqual(cpu_thread_command(cmd), cmd)
        self.assertEqual([cmd[i+1] for i,x in enumerate(cmd) if x == "-threads"], ["4","1","1","1","1","4"])

    def test_animated_input_no_ghost_and_silent_source(self):
        animated = self.image.with_name("animated.png")
        Image.new("RGBA",(4,4)).save(animated, save_all=True, append_images=[Image.new("RGBA",(4,4),"red")])
        self.assets["border"] = animated
        del self.recipe["source_overlay"]
        cmd, graph = self.build(audio=False)
        self.assertEqual(cmd.count("-loop"), 1)
        self.assertNotIn("sourceraw", graph)
        self.assertIn("[border]overlay=0:0:shortest=1", graph)
        self.assertIn("5:a:0", cmd)
        self.assertIn("15.800000", cmd)

    def test_nvenc_graph_and_loops_preserved(self):
        cmd, graph = self.build(cpu=False)
        self.assertEqual(cmd.count("-loop"), 2)
        self.assertEqual(graph.count("force_original_aspect_ratio=increase"), 2)
        self.assertNotIn("shortest=0", graph)

    def test_unbounded_input_and_output_are_still_capped(self):
        cmd = cpu_thread_command(["ffmpeg", "-threads", "0", "-i", "a", "-i", "b", "-threads", "16", "out"])
        for i, v in enumerate(cmd):
            if v in ("-i", "out"):
                self.assertEqual(cmd[i-2:i], ["-threads","4"])


if __name__ == "__main__":
    unittest.main()
