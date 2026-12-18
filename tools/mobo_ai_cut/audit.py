from splice import probe, cmd, base, checkv
from pathlib import Path
import json, hashlib, re


def review_points(nf, st, trans, flashback):
    """Include short split subtitles; the speech recognizer can miss a first word."""
    opening = [round(t * 25 / 4) for t in range(120)]
    if flashback:
        opening += [st + off for off in (-38, -5, -2, -1, 0, 1, 2, 5, 16, 33, 50, 75, 100)]
    points = sorted(
        set(
            [int(t * 25) + offset for t in trans for offset in (-12, 8) if 0 <= int(t * 25) + offset < nf]
            + list(range(0, nf, max(125, nf // 112)))
            + opening
            + [25, 49, 72, nf - 107, nf - 61]
            + list(range(nf - 350, nf - 82, 16))
        )
    )
    assert len(points) <= 36 * 11 and all(0 <= i < nf for i in points)
    return points


def audio_windows(duration, joins):
    """Union of the opening, ending and every join, in the order aselect outputs them."""
    spans = [(0, 32), (duration - 16, duration)] + [(s - 1.2, s + 1.3) for s in joins]
    merged = []
    for a, b in sorted(spans):
        if merged and a <= merged[-1][1]:
            merged[-1][1] = max(b, merged[-1][1])
        else:
            merged.append([max(a, 0), min(b, duration)])
    return merged


def audio_filter(segments):
    spans = "+".join(f"between(t,{a:.2f},{b:.2f})" for a, b in segments)
    return f"aselect='{spans}',asetpts=N/SR/TB"


def audit(n):
    data = json.load(open("cut%02d.json" % n))
    sp = data["spec"]
    f = sp["file"]
    nf = data["frames"]
    du = data["dur"]
    v, a = probe(f)["streams"][:2]
    checkv(f, nf)
    d = Path("qa%02d" % n)
    d.mkdir(exist_ok=True)
    dest = lambda nm: str(d / nm)
    assert a["codec_name"] == "aac" and v["codec_name"] == "h264" and int(a["channels"]) == 2 and du > 600
    delta = float(a["duration"]) - float(v["duration"])
    assert abs(delta) < 0.003, delta
    pts = [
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
                f,
            ]
        )
        .decode()
        .splitlines()
        if x.strip().lstrip("-").isdigit()
    ]
    assert sorted(pts) == list(range(0, nf * 1000, 1000)), (len(pts), nf, pts[:3])
    st = data["edl"][0][2]
    trans = [sum(v[2] for v in data["edl"][:k]) / 25 for k in range(1, len(data["edl"]))]
    shots = sorted(
        set(
            [
                max(2, min(st // 3, 36)),
                min(st + 16, nf - 360),
                int(nf * 0.26),
                int(nf * 0.48),
                int(nf * 0.73),
                nf - 180,
                nf - 110,
                nf - 18,
            ]
        )
    )
    notes = []
    print("decode", n, du, flush=True)
    log = dest("decode.log")
    args = base()
    args[args.index("-loglevel") + 1] = "info"
    args += [
        "-nostats",
        "-xerror",
        "-threads",
        "4",
        "-i",
        f,
        "-filter_complex_threads",
        "2",
        "-filter_complex",
        "[0:v]scale=252:448:flags=fast_bilinear,blackdetect=d=0.55:pix_th=0.048:pic_th=0.985,freezedetect=n=-54dB:d=2.4,split=2[v1][pic];[pic]select='"
        + "+".join("eq(n,%s)" % q for q in shots)
        + "',tile=4x2:nb_frames=8[frames];[0:a]ebur128=peak=sample:framelog=verbose,silencedetect=n=-46dB:d=1.3[a]",
        "-map",
        "[frames]",
        "-frames:v",
        "1",
        "-q:v",
        "3",
        "-threads",
        "1",
        "-update",
        "1",
        dest("check.jpg"),
        "-map",
        "[v1]",
        "-map",
        "[a]",
        "-fps_mode",
        "passthrough",
        "-f",
        "null",
        "-",
    ]
    # One full decode covers both the technical audit and the visual review.
    # Sample the opening at 4 fps and the actual rewind down to individual frames.
    points = review_points(nf, st, trans, sp.get("structure") == "flashback")
    k = args.index("-filter_complex") + 1
    args[k] = (
        args[k].replace("split=2[v1][pic]", "split=3[v1][pic][review]")
        + ";[review]select="
        + chr(39)
        + "+".join("eq(n,%d)" % j for j in points)
        + chr(39)
        + ",scale=162:288[grid]"
    )
    args += ["-map", "[grid]", "-fps_mode", "passthrough", "-threads", "1", "-q:v", "4", dest("f%04d.jpg")]
    k = args.index("-filter_complex") + 1
    args[k] = args[k].replace(
        "split=3[v1][pic][review]", "split=3[v0][pic][review];[v0]select='gte(n,%d)',showinfo[v1]" % (nf - 2)
    )
    cmd(args, log)
    from PIL import Image, ImageDraw, ImageFont

    font = ImageFont.truetype("/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf", 14)
    for z in range(0, len(points), 36):
        page = points[z : z + 36]
        canvas = Image.new("RGB", (162 * 6, 308 * ((len(page) + 5) // 6)))
        draw = ImageDraw.Draw(canvas)
        for j, pos in enumerate(page):
            x, y = j % 6 * 162, j // 6 * 308
            with Image.open(dest("f%04d.jpg" % (z + j + 1))) as im:
                canvas.paste(im, (x, y + 20))
            draw.text((x + 3, y + 1), "%.2fs" % (pos / 25), font=font, fill="#ffd56a")
        canvas.save(dest("joins%02d.jpg" % (z // 36)), quality=87)
    lines = Path(log).read_text(errors="ignore")
    assert re.search(r"showinfo.*?n:\s+1\s+pts:", lines), lines[-500:]
    lufs, peak = [
        float(re.findall(p, lines)[-1]) for p in (r"I:\s+(-?[0-9.]+) LUFS", r"Peak:\s+(-?[0-9.]+) dBFS")
    ]
    check = [
        x[x.find("]") + 1 :].strip()[:120]
        for x in lines.splitlines()
        if any(
            k in x.lower()
            for k in ["silence_", "black_start", "freeze_", "corrupt", "invalid", "error while"]
        )
    ]
    segments = audio_windows(du, trans)
    cmd(
        base()
        + [
            "-i",
            f,
            "-vn",
            "-af",
            audio_filter(segments),
            "-ac",
            "1",
            "-ar",
            "16000",
            "-b:a",
            "32k",
            dest("sound.mp3"),
        ]
    )
    sha = hashlib.sha256()
    md = hashlib.md5()
    with open(f, "rb") as fd:
        pre = fd.read(32768)
        assert b"moov" in pre and b"ftyp" in pre
        fd.seek(0)
        for block in iter(lambda: fd.read(2**22), b""):
            md.update(block)
            sha.update(block)
    obj = dict(
        n=n,
        frames=nf,
        duration=du,
        delta=round(delta, 5),
        lufs=lufs,
        peak=peak,
        observations=check,
        notes=notes,
        sha=sha.hexdigest(),
        md=md.hexdigest(),
        size=Path(f).stat().st_size,
        shots=shots,
        edl=data["edl"],
        spec=sp,
    )
    from common import save
    save(dest("record.json"), obj)
    return obj
