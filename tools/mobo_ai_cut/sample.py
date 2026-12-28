"""Acquire only free episodes, extract dialogue and visual evidence, keep actual media local."""

import functools
import json
import re
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor
from copy import copy
from urllib.parse import urlsplit

from common import current, load, require, save


def cmd(args):
    try:
        return subprocess.check_output(args, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL, timeout=1000)
    except subprocess.CalledProcessError as e:
        raise ValueError(e.stderr[-240:].decode("utf8", "replace")) from None


def probe(path):
    return json.loads(cmd(["ffprobe", "-v", "error", "-of", "json", "-show_streams", str(path)]))["streams"]


def download(row, epi, root):
    import requests

    i = int(epi["epis_no"])
    u = epi["epis_url"]
    p = urlsplit(u)
    require(
        1 <= i < row["pay"] and p.scheme == "https" and p.hostname.endswith(".cdreader.com"),
        "free source validation",
    )
    f = root / ("e%02d.mp4" % i)
    if not f.is_file():
        require(shutil.disk_usage(str(root)).free > 35 * 1024**3, "disk reserve")
        with requests.get(u, stream=True, timeout=(8, 45), allow_redirects=False) as r:
            require(r.status_code == 200, "source status %s" % r.status_code)
            temp = f.with_suffix(".part")
            with temp.open("wb") as out:
                for b in r.iter_content(262144):
                    out.write(b)
            require(
                not r.headers.get("Content-Length")
                or temp.stat().st_size == int(r.headers["Content-Length"]),
                "short read",
            )
            temp.replace(f)
    video, audio = probe(f)[:2]
    require(
        video["codec_name"] == "h264"
        and video["r_frame_rate"] == "25/1"
        and video["height"] == 1920
        and video["width"] == 1080
        and audio["codec_type"] == "audio",
        "incompatible source",
    )
    nf = int(video["nb_frames"])
    require(abs(float(video["duration"]) - nf / 25) < 0.08, "variable frame rate")
    save(f.with_suffix(".json"), dict(story_id=row["sid"], streams=[video, audio]))
    return {"ep": i, "dur": round(nf / 25, 2)}


@functools.lru_cache(1)
def engine():
    from faster_whisper import WhisperModel

    return WhisperModel("small", device="cpu", compute_type="int8", cpu_threads=3, local_files_only=True)


def transcribe(video, dest, lang):
    if dest.exists():
        return load(dest)
    wav = dest.with_suffix(".wav")
    cmd(
        [
            "ffmpeg",
            "-v",
            "error",
            "-nostdin",
            "-y",
            "-i",
            str(video),
            "-vn",
            "-ar",
            "16000",
            "-ac",
            "1",
            str(wav),
        ]
    )
    from gpu_speech import offload

    remote = offload(wav, lang)
    if remote is not None:
        save(dest, remote)
        wav.unlink(missing_ok=True)
        return remote
    segments, info = engine().transcribe(
        str(wav),
        language=lang,
        beam_size=1,
        word_timestamps=True,
        vad_filter=True,
        condition_on_previous_text=False,
    )
    lines = []
    for s in segments:
        if not s.text.strip() or s.no_speech_prob > 0.84:
            continue
        words = [
            [round(float(w.start), 2), round(float(w.end), 2), w.word]
            for w in s.words
            if w.probability > 0.20
        ]
        lines.append([round(float(s.start), 2), round(float(s.end), 2), s.text.strip(), words])
    wav.unlink(missing_ok=True)
    rec = {"language": info.language, "lines": lines, "engine": "cpu-small"}
    save(dest, rec)
    return rec


def contact(src, out, duration, step=10):
    """Chronological overview with timestamps, no interpolation."""
    from PIL import Image, ImageDraw, ImageFont

    black = out.with_suffix(".black")
    if out.exists() and black.exists():
        return load(black)
    count = min(36, max(4, round(duration / step)))
    pts = [round(k * duration / count, 1) for k in range(count)]
    scan = subprocess.run(
        [
            "ffmpeg",
            "-v",
            "info",
            "-threads",
            "3",
            "-i",
            str(src),
            "-an",
            "-filter_threads",
            "2",
            "-vf",
            "scale=126:224:flags=fast_bilinear,blackdetect=d=0.45:pix_th=0.05:pic_th=0.98,fps=%s/%s:start_time=0:round=up"
            % (count, round(duration)),
            "-pix_fmt",
            "rgb24",
            "-f",
            "rawvideo",
            "-",
        ],
        capture_output=True,
        check=True,
        timeout=520,
        stdin=subprocess.DEVNULL,
    )
    frames = scan.stdout
    gaps = [
        [float(a), float(b)]
        for a, b in re.findall(
            r"black_start:([0-9.]+) black_end:([0-9.]+)", scan.stderr.decode(errors="ignore")
        )
    ]
    save(black, gaps)
    stride = 126 * 224 * 3
    sheet = Image.new("RGB", (126 * 6, 244 * ((count + 5) // 6)))
    font = ImageFont.truetype("/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf", 14)
    draw = ImageDraw.Draw(sheet)
    for j, sec in enumerate(pts):
        i = min(j, len(frames) // stride - 1)
        x = (j % 6) * 126
        y = (j // 6) * 244
        sheet.paste(Image.frombytes("RGB", (126, 224), frames[i * stride : i * stride + stride]), (x, y + 20))
        draw.text((x + 5, y + 1), "%s  %.1fs" % (src.stem, sec), font=font, fill="#FFCF65")
    sheet.save(out, quality=86)
    return gaps


class NoSourceToday(ValueError):
    """The provider explicitly reports no video. Recheck eligibility next day."""


class EpisodeResponse:
    """Observe one existing read without storing URLs or sending a second request."""

    def __init__(self, provider):
        self.provider = provider
        self.empty = False

    def _post(self, endpoint, body):
        response = self.provider._post(endpoint, body)
        if endpoint == "/api/story/getepislist" and response.status_code == 200:
            data = response.json()
            self.empty = (
                isinstance(data, dict)
                and data.get("code") == -1
                and data.get("message") == "The video cannot be empty. Please check."
                and data.get("data") in (None, [])
            )
        return response


def episode_list(content, sid):
    # The shared client's read_response normally merges application errors,
    # transport failures and throttling into the same provider_read_failed.
    isolated = copy(content)
    reader = EpisodeResponse(content.provider)
    isolated.provider = reader
    try:
        result = isolated.episodes(sid, refresh=True)
    except Exception as exc:
        if reader.empty and getattr(exc, "code", "") == "provider_read_failed":
            raise NoSourceToday("provider_no_video") from None
        raise
    return result["list"]


def study(rt, row, root):
    current(rt, row)
    r = root / "r01"
    r.mkdir(parents=True, exist_ok=True)
    if (root / "source.json").exists():
        return load(root / "source.json")
    eps = [e for e in episode_list(rt.ct, row["sid"]) if 0 < e["epis_no"] < row["pay"]]
    eps = eps[:12]
    require([e["epis_no"] for e in eps] == list(range(1, len(eps) + 1)) and eps, "free episode gap")
    with ThreadPoolExecutor(2) as pool:
        facts = list(pool.map(lambda e: download(row, e, r), eps))
    duration = sum(e["dur"] for e in facts)
    # Compare actual frames. A shorter margin can still fit a complete story
    # after trimming. The checked body must independently exceed 600 seconds.
    require(sum(round(e["dur"] * 25) for e in facts) > 600 * 25, "insufficient free duration")
    spoken = None
    # One independent chronological scan per story. Do not hold up speech
    # recognition on the 1080p black-frame and thumbnail decode.
    with ThreadPoolExecutor(max_workers=1) as scan:
        sheets = []
        for ep in facts:
            stem = "e%02d" % ep["ep"]
            src = r / (stem + ".mp4")
            sheets.append(scan.submit(contact, src, r / (stem + ".jpg"), ep["dur"]))
            rec = transcribe(src, r / (stem + ".speech"), spoken)
            if len(rec["lines"]) >= 6:
                spoken = rec["language"]
            ep["lines"] = rec["lines"]
            ep["language"] = rec["language"]
            ep["engine"] = rec.get("engine", "cpu-small")
        for ep, sheet in zip(facts, sheets):
            ep["black"] = sheet.result()
    require(sum(len(e["lines"]) for e in facts) > 10, "dialogue evidence unavailable")
    data = dict(sid=row["sid"], dur=round(duration, 2), episodes=facts)
    save(root / "source.json", data)
    return data
