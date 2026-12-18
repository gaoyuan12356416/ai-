"""Continuous 25 fps evidence around every join in the rendered movie."""

from array import array
import math
from pathlib import Path
from tempfile import TemporaryDirectory

from common import require
from splice import base, cmd

FPS = 25
RATE = 16000
WIDTH, HEIGHT = 198, 352
LABEL = 24


def points(qa):
    """First frame on each new side, including the separately rendered end card."""
    result = []
    frame = 0
    require(qa["edl"], "missing edit timeline")
    for _, _, count, _ in qa["edl"]:
        require(type(count) is int and count > 0, "invalid edit length")
        frame += count
        require(frame <= qa["frames"], "edit exceeds rendered length")
        if frame < qa["frames"]:
            result.append(frame)
    return result


def _levels(pcm, before, after):
    """100 ms mono RMS in dBFS. Keep short outside bins aligned to the cut."""
    samples = array("f", pcm)
    pivot = before * RATE // FPS
    end = (before + after) * RATE // FPS
    # The renderer allows a track length difference below 3 ms.
    require(len(samples) >= end - RATE * 3 // 1000, "incomplete join audio")
    step = RATE // 10
    levels = []
    for pos in range(pivot - math.ceil(pivot / step) * step, end, step):
        block = samples[max(0, pos) : min(pos + step, end)]
        power = sum(x * x for x in block) / len(block)
        levels.append(round(10 * math.log10(max(power, 1e-12)), 1))
    return levels


def _sheet(rgb, frame, start, stop, path):
    from PIL import Image, ImageDraw, ImageFont

    stride = WIDTH * HEIGHT * 3
    require(len(rgb) == (stop - start) * stride, "missing frames at join %d" % frame)
    canvas = Image.new("RGB", (WIDTH * 10, (HEIGHT + LABEL) * 5), "#121212")
    draw = ImageDraw.Draw(canvas)
    font_path = Path("/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf")
    font = ImageFont.truetype(str(font_path), 16) if font_path.is_file() else ImageFont.load_default()
    for i in range(start, stop):
        offset = i - frame
        row, col = divmod(FPS + offset, 10)
        x, y = col * WIDTH, row * (HEIGHT + LABEL)
        k = (i - start) * stride
        tile = Image.frombytes("RGB", (WIDTH, HEIGHT), rgb[k : k + stride])
        canvas.paste(tile, (x, y + LABEL))
        color = "#144367" if offset < 0 else "#10604C" if offset > 0 else "#AF3E00"
        draw.rectangle((x, y, x + WIDTH - 1, y + LABEL - 1), fill=color)
        tag = "CUT" if offset == 0 else "%+d" % offset
        draw.text((x + 6, y + 2), "%.2fs  %s" % (i / FPS, tag), font=font, fill="white")
    canvas.save(path, quality=91)
    require(path.stat().st_size <= 5242880, "oversized join sheet")


def build(folder, qa):
    """Seek in the final MP4. Each sheet is row-major with CUT in row 3, column 6."""
    folder = Path(folder)
    movie = folder / qa["spec"]["file"]
    directory = folder / "qa01"
    directory.mkdir(exist_ok=True)
    result = []
    with TemporaryDirectory(dir=directory) as tmp:
        pcm = Path(tmp) / "mono.f32"
        for frame in points(qa):
            start, stop = max(0, frame - FPS), min(qa["frames"], frame + FPS)
            # Input seeking decodes preroll. Keep every presented frame without FPS resampling.
            rgb = cmd(base() + [
                "-xerror", "-threads", "2", "-ss", str(start / FPS),
                "-t", str((stop - start) / FPS), "-i", str(movie),
                "-map", "0:v:0", "-vf", "scale=%d:%d:flags=lanczos" % (WIDTH, HEIGHT),
                "-fps_mode", "passthrough", "-threads", "1", "-pix_fmt", "rgb24",
                "-f", "rawvideo", "pipe:1",
                "-map", "0:a:0", "-ac", "1", "-ar", str(RATE), "-f", "f32le", str(pcm),
            ])
            path = directory / ("seam-%06d.jpg" % frame)
            _sheet(rgb, frame, start, stop, path)
            levels = _levels(pcm.read_bytes(), frame - start, stop - frame)
            result.append(dict(frame=frame, start=start, stop=stop,
                               sheet=path.relative_to(folder).as_posix(), levels=levels))
    return result
