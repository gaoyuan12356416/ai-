import shutil
import subprocess
import unittest
from array import array
from pathlib import Path
from tempfile import TemporaryDirectory

from seam_media import HEIGHT, LABEL, WIDTH, _levels, build, points


def timeline(*lengths, total):
    return dict(frames=total, edl=[["e%d.mp4" % i, 0, n, None] for i, n in enumerate(lengths)],
                spec={"file": "test.mp4"})


class SeamMedia(unittest.TestCase):
    def test_short_adjacent_segments_and_tail(self):
        self.assertEqual(points(timeline(792, 36, 38, total=948)), [792, 828, 866])
        self.assertEqual(points(timeline(792, 36, 38, total=866)), [792, 828])
        with self.assertRaises(ValueError):
            points(timeline(792, 36, 38, total=865))

    def test_levels_preserve_partial_edge_bins_and_cut(self):
        data = array("f", [0.5] * 640 + [0.25] * 1920)
        self.assertEqual(_levels(data.tobytes(), 1, 3), [-6.0, -12.0, -12.0])
        with self.assertRaisesRegex(ValueError, "incomplete"):
            _levels(data.tobytes(), 25, 25)

    @unittest.skipUnless(shutil.which("ffmpeg"), "requires FFmpeg")
    def test_four_frame_flash_and_overlapping_windows(self):
        from PIL import Image

        with TemporaryDirectory() as temp:
            root = Path(temp)
            # Four white frames between black frames. Seek from different offsets to test alignment.
            subprocess.run([
                "ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i",
                "color=black:s=90x160:r=25:d=3,drawbox=color=white:t=fill:enable='between(n,26,29)'",
                "-f", "lavfi", "-i", "anullsrc=r=48000:d=3",
                "-c:v", "libx264", "-threads", "1", "-c:a", "aac", str(root / "test.mp4"),
            ], check=True, timeout=30)
            result = build(root, timeline(10, 16, 4, 40, total=75))
            self.assertEqual([(r["start"], r["stop"]) for r in result],
                             [(0, 35), (1, 51), (5, 55), (45, 75)])
            self.assertEqual([len(r["levels"]) for r in result], [14, 20, 20, 12])
            for r in result:
                with Image.open(root / r["sheet"]) as image:
                    lit = []
                    for i in range(r["start"], r["stop"]):
                        row, col = divmod(25 + i - r["frame"], 10)
                        pixel = (col * WIDTH + WIDTH // 2, row * (HEIGHT + LABEL) + LABEL + HEIGHT // 2)
                        if image.getpixel(pixel)[0] > 128:
                            lit.append(i)
                    self.assertEqual(lit, [26, 27, 28, 29] if r["frame"] < 70 else [])
