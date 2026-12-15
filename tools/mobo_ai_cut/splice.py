"""Frame-accurate smart copy, partial GOP encoding, sound mix and conform."""

import os, json, subprocess, re, hashlib
from pathlib import Path

os.umask(0o077)


def cmd(args, log=None):
    if log:
        with open(log, "wb") as f:
            p = subprocess.run(args, stdin=subprocess.DEVNULL, stdout=f, stderr=f, timeout=1200)
        if p.returncode:
            raise ValueError(Path(log).read_text(errors="replace")[-400:])
    else:
        p = subprocess.run(
            args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=1200
        )
        if p.returncode:
            raise ValueError(p.stderr.decode(errors="replace")[-400:])
        return p.stdout


def probe(name):
    return json.loads(cmd(["ffprobe", "-v", "error", "-show_format", "-show_streams", "-of", "json", name]))


def checkv(name, nb):
    v = probe(name)["streams"][0]
    assert (
        int(v["nb_frames"]) == nb
        and v["r_frame_rate"] == "25/1"
        and v["width"] == 1080
        and v["height"] == 1920
    ), (name, nb, v.get("nb_frames"), v.get("r_frame_rate"))


def base():
    return ["ffmpeg", "-nostdin", "-hide_banner", "-y", "-loglevel", "error", "-filter_threads", "2"]


def encode():
    return [
        "-an",
        "-sn",
        "-dn",
        "-c:v",
        "libx264",
        "-threads",
        "4",
        "-preset",
        "veryfast",
        "-crf",
        "18",
        "-maxrate",
        "6200k",
        "-bufsize",
        "12400k",
        "-g",
        "50",
        "-bf",
        "2",
        "-x264-params",
        "b-adapt=0:open-gop=0",
        "-profile:v",
        "high",
        "-level:v",
        "4.0",
        "-colorspace",
        "bt709",
        "-color_primaries",
        "bt709",
        "-color_trc",
        "bt709",
        "-color_range",
        "tv",
        "-video_track_timescale",
        "25000",
        "-fps_mode",
        "passthrough",
    ]


def wash(edge, count):
    """A single 5-frame, low-opacity white wash straddling the cut. No inserted frames."""
    if edge is None:
        return ""
    levels = {"out": (0.06, 0.16), "in": (0.26, 0.16, 0.06)}[edge]
    offset = count - len(levels) if edge == "out" else 0
    return "".join(
        "drawbox=x=0:y=0:w=iw:h=ih:color=white@%.2f:t=fill:enable='eq(n,%d)'," % (alpha, offset + j)
        for j, alpha in enumerate(levels)
    )


def raw(i, ss, count, name, img=None, edge=None):
    enc = base() + ["-threads", "3", "-ss", str(ss / 25), "-i", i]
    if img:
        t = count / 25
        enc += [
            "-loop",
            "1",
            "-framerate",
            "25",
            "-i",
            img,
            "-filter_complex_threads",
            "2",
            "-filter_complex",
            "[0:v]"
            + wash(edge, count)
            + "format=yuv420p,setpts=PTS-STARTPTS[a];[1:v]format=rgba,fade=t=in:st=0:d=0.12:alpha=1,fade=t=out:st=%.3f:d=0.28:alpha=1[b];[a][b]overlay=0:0:shortest=1,setsar=1[out]"
            % max(0.2, t - 0.32),
            "-map",
            "[out]",
        ]
    else:
        enc += ["-map", "0:v:0"]
        if edge:
            enc += ["-vf", wash(edge, count) + "format=yuv420p"]
    cmd(enc + ["-frames:v", str(count)] + encode() + [name])
    checkv(name, count)


def tail(i, ss, count, name, img):
    enc = (
        base()
        + [
            "-ss",
            str(ss / 25),
            "-threads",
            "2",
            "-i",
            i,
            "-loop",
            "1",
            "-framerate",
            "25",
            "-i",
            img,
            "-filter_complex_threads",
            "2",
            "-filter_complex",
            "[0:v]trim=end_frame=1,scale=2160:3840:flags=bicubic,zoompan=z='1.02+on*0.00072':x='iw/2-iw/zoom/2':y='ih*.34-ih*.34/zoom':d=%s:s=1080x1920:fps=25,setsar=1,format=yuv420p[b];[1:v]format=rgba,fade=t=in:st=0:d=0.26:alpha=1[u];[b][u]overlay=0:0:shortest=1[out]"
            % count,
            "-map",
            "[out]",
            "-frames:v",
            str(count),
        ]
        + encode()
        + [name]
    )
    cmd(enc)
    checkv(name, count)


def measure(f):
    x = subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-hide_banner",
            "-nostats",
            "-v",
            "info",
            "-i",
            f,
            "-vn",
            "-af",
            "ebur128=peak=sample:framelog=verbose",
            "-f",
            "null",
            "-",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        check=True,
    ).stderr.decode(errors="replace")
    return [float(re.findall(p, x)[-1]) for p in (r"I:\s+(-?[0-9.]+) LUFS", r"Peak:\s+(-?[0-9.]+) dBFS")]


def audio(edl, nd, sd, endtone):
    basec = base()
    filters = []
    for idx, (i, ss, count, stamp) in enumerate(edl):
        basec += ["-ss", str(ss / 25), "-t", str(count / 25 + 0.05), "-i", i]
        start = 0.075 if stamp else 0.018
        out = 0.25 if idx == len(edl) - 1 else 0.12 if (idx + 1 < len(edl) and edl[idx + 1][3]) else 0.028
        filters += [
            "[%s:a]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,apad,atrim=end_sample=%s,asetpts=N/SR/TB,afade=t=in:d=%s,afade=t=out:st=%.3f:d=%.3f[u%d]"
            % (idx, count * 1920, start, count / 25 - out, out, idx)
        ]
    basec += ["-i", endtone]
    filters += [
        "".join("[u%d]" % i for i in range(len(edl)))
        + "concat=n=%d:v=0:a=1,apad,atrim=end_sample=%s[body]" % (len(edl), nd * 1920),
        "[%d:a]adelay=%d|%d[pad]" % (len(edl), (nd - sd - 7) * 40, (nd - sd - 7) * 40),
        "[body][pad]amix=inputs=2:duration=first:normalize=0[m]",
    ]
    cmd(
        basec
        + [
            "-filter_complex_threads",
            "2",
            "-filter_complex",
            ";".join(filters),
            "-map",
            "[m]",
            "-ar",
            "48000",
            "-c:a",
            "pcm_s16le",
            "mix.wav",
        ]
    )
    lev, pk = measure("mix.wav")
    gain = min(-15.4 - lev, 6)
    cmd(
        base()
        + [
            "-i",
            "mix.wav",
            "-af",
            "volume=%.3fdB,alimiter=limit=0.606:attack=5:release=85:level=0:latency=1,apad,atrim=end_sample=%s"
            % (gain, nd * 1920),
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            "-ar",
            "48000",
            "sound.m4a",
        ]
    )
    measured, peak = measure("sound.m4a")
    if not (-17 <= measured <= -13 and peak < -0.1):
        measured, peak = repair_mix(nd)
    print("sound", lev, pk, gain, "aac", measured, peak, flush=True)


def repair_mix(nd):
    # AAC can overshoot even when PCM passes. Return to the source mix, not the encoded file.
    expr = (
        "loudnorm=I=-14.5:TP=-4:LRA=10,aresample=48000,alimiter=limit=0.58:level=0:latency=1,apad,atrim=end_sample=%s"
        % (nd * 1920)
    )
    cmd(base() + ["-i", "mix.wav", "-af", expr, "-ar", "48000", "-c:a", "aac", "-b:a", "224k", "safe.m4a"])
    measured, peak = measure("safe.m4a")
    if not (-17 <= measured <= -13 and peak < 0):
        raise ValueError("unsafe audio after normalization")
    Path("safe.m4a").replace("sound.m4a")
    return measured, peak


def produce(spec):
    n = spec["n"]
    rank = spec["rank"]
    folder = Path("take%02d" % n)
    folder.mkdir(exist_ok=True)
    os.chdir(str(folder))
    try:
        lens = []

        def src(j):
            return "../r%02d/e%02d.mp4" % (rank, j)

        for j in range(1, max(i[0] for i in spec["list"]) + 1):
            ob = json.loads(Path(src(j)).with_suffix(".json").read_text())
            assert ob["story_id"] == spec["sid"]
            v = next(s for s in ob["streams"] if s["codec_type"] == "video")
            assert v["r_frame_rate"] == "25/1" and v["height"] == 1920 and v["width"] == 1080
            lens.append(int(v["nb_frames"]))
        edl = []
        for j, a, b, stamp in spec["list"]:
            assert 0 < j < spec["pay"]
            lo = round(a * 25) if a >= 0 else lens[j - 1] + round(a * 25)
            hi = round(b * 25) if b > 0 else lens[j - 1] + round(b * 25)
            assert 0 <= lo < hi <= lens[j - 1] and hi - lo > 5, (j, lo, hi, lens[j - 1])
            edl.append([src(j), lo, hi - lo, stamp])
        sd = 82
        nd = sum(c for _, _, c, _ in edl) + sd
        assert nd - sd > 15000, (n, nd)
        print("duration", n, nd / 25, flush=True)
        audio(edl, nd, sd, "../score%d.wav" % spec["tone"])
        items = []
        cursor = 0
        bounds = []
        for j, (s, a, c, stamp) in enumerate(edl):
            b = min(c, stamp[1]) if stamp else 0
            if 0 < c - b < 8 and b:
                b = c
            for off, count, art in [
                (0, b, "../%02d_%s.png" % (n, stamp[0]) if b else None),
                (b, c - b, None),
            ]:
                if count == 0:
                    continue
                edge = None
                if spec.get("transition") == "soft":
                    if j == 0 and off + count == c:
                        edge = "out"
                    elif j == 1 and off == 0:
                        edge = "in"
                key = json.dumps(
                    [
                        s,
                        a + off,
                        count,
                        hashlib.sha256(Path(art).read_bytes()).hexdigest() if art else None,
                        edge,
                    ]
                )
                f = "p" + hashlib.md5(key.encode()).hexdigest()[:13] + ".mp4"
                if not Path(f).exists():
                    for prev in Path("../..").glob("v[123]/take01/" + f):
                        if prev.resolve() == Path(f).resolve():
                            continue
                        try:
                            checkv(str(prev), count)
                            os.link(prev, f)
                            break
                        except (OSError, ValueError, AssertionError):
                            continue
                if Path(f).exists():
                    try:
                        checkv(f, count)
                    except Exception:
                        Path(f).unlink(missing_ok=True)
                        raw(s, a + off, count, f, art, edge)
                elif edge:
                    raw(s, a + off, count, f, art, edge)
                else:
                    rawfast(s, a + off, count, f, art)
                items.append("file '%s'" % f)
                cursor += count
                bounds.append(cursor)
                print(n, j, cursor, nd, flush=True)
        ep, sec = spec["end"]
        t = round(sec * 25) if sec >= 0 else lens[ep - 1] + round(sec * 25)
        assert 0 <= t < lens[ep - 1]
        tail(src(ep), t, sd, "end.mp4", "../%02d_end.png" % n)
        Path("edit.txt").write_text("\n".join(items + ["file 'end.mp4'"]) + "\n")
        data = {"dur": nd / 25, "frames": nd, "edl": edl, "bounds": bounds, "spec": spec}
        Path("../cut%02d.json" % n).write_text(json.dumps(data))
        print(n, "encoded", flush=True)
    finally:
        os.chdir("..")


def rawfast(i, ss, count, name, img=None):
    if img is not None:
        return raw(i, ss, count, name, img)
    v = probe(i)["streams"][0]
    F = int(v["nb_frames"])
    if v["profile"] != "High" or v["level"] != 40 or v["has_b_frames"] != 2:
        return raw(i, ss, count, name)
    if ss == 0 and count == F:
        cmd(
            base()
            + ["-i", i, "-map", "0:v:0", "-an", "-c:v", "copy", "-video_track_timescale", "25000", name]
        )
        return checkv(name, count)
    keys = [
        int(round(float(a.split(",")[0]) * 25))
        for a in cmd(
            [
                "ffprobe",
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-show_packets",
                "-show_entries",
                "packet=pts_time,flags",
                "-of",
                "csv=p=0",
                i,
            ]
        )
        .decode()
        .splitlines()
        if "K" in a
    ]
    a = min([k for k in keys if k >= ss] + [F])
    b = max([k for k in keys + [F] if k <= ss + count] + [0])
    if b - a < 80 or (0 < a - ss < 5) or (0 < ss + count - b < 5):
        return raw(i, ss, count, name)
    try:
        ls = []
        if a > ss:
            raw(i, ss, a - ss, "pre.mp4")
            ls.append("file 'pre.mp4'")
        cmd(
            base()
            + [
                "-ss",
                str(a / 25),
                "-i",
                i,
                "-map",
                "0:v:0",
                "-frames:v",
                str(b - a),
                "-an",
                "-c:v",
                "copy",
                "-video_track_timescale",
                "25000",
                "full.mp4",
            ]
        )
        checkv("full.mp4", b - a)
        ls.append("file 'full.mp4'")
        if ss + count > b:
            raw(i, b, ss + count - b, "post.mp4")
            ls.append("file 'post.mp4'")
        Path("splice.txt").write_text("\n".join(ls) + "\n")
        cmd(
            base()
            + [
                "-f",
                "concat",
                "-safe",
                "0",
                "-i",
                "splice.txt",
                "-c:v",
                "copy",
                "-an",
                "-video_track_timescale",
                "25000",
                name,
            ]
        )
        checkv(name, count)
    except Exception as ex:
        print("conform fallback", i, ss, count, str(ex)[-210:], flush=True)
        return raw(i, ss, count, name)


def normalize(n):
    data = json.load(open("cut%02d.json" % n))
    spec = data["spec"]
    wd = Path("take%02d" % n)
    f = spec["file"]
    paths = wd.joinpath("edit.txt").read_text().splitlines()
    prev = 0
    items = []
    for s, cur in zip(paths, data["bounds"] + [data["frames"]]):
        items.extend([s, "duration %.6f" % ((cur - prev) / 25)])
        prev = cur
    assert len(items) == 2 * len(paths)
    wd.joinpath("sync.txt").write_text("\n".join(items) + "\n")
    tmp = "checktime%d.mp4" % n
    cmd(
        base()
        + [
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(wd / "sync.txt"),
            "-i",
            str(wd / "sound.m4a"),
            "-map",
            "0:v:0",
            "-map",
            "1:a:0",
            "-c",
            "copy",
            "-metadata",
            "title=" + spec["name"],
            "-metadata",
            "comment=" + spec["tag"],
            "-movflags",
            "+faststart",
            "-video_track_timescale",
            "25000",
            tmp,
        ]
    )
    v, a = probe(tmp)["streams"][:2]
    checkv(tmp, data["frames"])
    delta = round(float(v["duration"]) - float(a["duration"]), 6)
    pts = sorted(
        int(x)
        for x in cmd(
            [
                "ffprobe",
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-show_packets",
                "-show_entries",
                "packet=pts",
                "-of",
                "csv=p=0",
                tmp,
            ]
        )
        .decode()
        .splitlines()
        if x.strip().lstrip("-").isdigit()
    )
    bad = [(j, p) for j, p in enumerate(pts) if p != j * 1000]
    assert not bad and abs(delta) < 0.003 and len(pts) == data["frames"], (n, delta, bad[:4])
    Path(tmp).replace(f)
    Path("sync%02d.ok" % n).touch()
    print("conformed", n, delta, len(pts), flush=True)
