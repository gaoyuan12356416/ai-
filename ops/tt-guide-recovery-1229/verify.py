"""Verify the effective TT launcher in a private test mount or a running service mount."""
import json
import os
import runpy
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

base = Path("/data/tt-post-gpu")
os.environ["TT_POST_GPU_CODE_GUIDE_DIR"] = str(base / "releases/cinema-fd4d1108/code_guide")
os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
sys.path.insert(0, str(base / "current"))
from features.tt_gpu import worker

ff = base / "ffmpeg/ffmpeg"
cfg = SimpleNamespace(ffmpeg_bin=str(ff), video_encoder="hevc_nvenc",
                      font_file=base / "assets/DejaVuSans-Bold.ttf")
adapter = runpy.run_path(str(ff))


def validate(folder, render=False):
    source, out = folder / "source.mp4", folder / "prepared.mp4"
    if render:
        subprocess.run([str(ff), "-v", "error", "-nostdin", "-f", "lavfi", "-i",
                        "color=s=180x320:r=30:d=2", "-c:v", "libx264", "-threads", "2",
                        str(source)], check=True, timeout=25)
    for style in ("classic", worker.CINEMA_STYLE):
        guide = dict(code="QA17", handle="sample")
        if style == worker.CINEMA_STYLE:
            guide["style"] = style
        worker._guide_assets(guide)
        for seconds, audio in [(180, True), (580, False), (2, False)]:
            cmd = worker.build_code_guide_command(cfg, source, out, seconds, audio, guide, 15)
            if adapter["adapt_arguments"](cmd[1:]) != cmd[1:]:
                raise RuntimeError("guide command changed")
            try:
                adapter["adapt_arguments"](cmd[1:-1] + [str(folder / "other.mp4")])
            except ValueError:
                pass
            else:
                raise RuntimeError("unexpected output accepted")
        if render:
            subprocess.run(cmd, check=True, timeout=110)
            info = json.loads(subprocess.check_output([
                str(base / "ffmpeg/ffprobe"), "-v", "error", "-show_streams", "-show_format",
                "-of", "json", str(out)], timeout=20))
            video = next(s for s in info["streams"] if s["codec_type"] == "video")
            length = float(info["format"]["duration"])
            if (video["codec_name"], video["width"], video["height"], video["avg_frame_rate"]) != (
                    "hevc", 720, 1280, "30/1") or abs(length - (2 + worker.GUIDE_SECONDS)) > .06:
                raise RuntimeError("unexpected isolated output")
            print(style, "encoded HEVC 720x1280 30fps", length, flush=True)
        print(style, "short and long vectors + invalid output checked", flush=True)


if __name__ == "__main__":
    if sys.argv[1:] == ["render"]:
        with TemporaryDirectory(prefix="restore-", dir=base / "validation") as tmp:
            work = Path(tmp) / "direct_outro/jobs/QA17"
            work.mkdir(parents=True)
            validate(work, render=True)
    elif sys.argv[1:] == ["check"]:
        validate(Path("/data/tt-post-publisher/direct-outro-work/jobs/approved-test"))
    else:
        raise SystemExit("choose render (isolated mount only) or check")
