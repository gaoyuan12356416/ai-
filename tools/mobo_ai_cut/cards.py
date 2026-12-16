from PIL import Image, ImageFont, ImageDraw
import numpy as np, math, wave
from pathlib import Path

colors = ["#FFD983", "#BAE4FB", "#FFD1BB", "#EBE2FF", "#FFE59E", "#A5EACC"]


def font(lang, size, bold=True):
    if lang in ("ja", "ko"):
        return ImageFont.truetype(
            "/usr/share/fonts/google-noto-cjk/NotoSansCJK-Bold.ttc", size, index=int(lang == "ko")
        )
    return ImageFont.truetype("/usr/share/fonts/google-crosextra-carlito/Carlito-Bold.ttf", size)


def grad(top):
    c = np.arange(1920, dtype=float)
    a = (
        np.interp(c, [0, 170, 315, 540, 700, 1920], [199, 172, 110, 0, 0, 0] if top else [0] * 6)
        if top
        else np.interp(c, [0, 560, 850, 1080, 1490, 1920], [0, 0, 131, 250, 255, 255])
    )
    im = Image.new("RGBA", (1080, 1920), (9, 10, 19, 0))
    im.putalpha(Image.fromarray(a.astype(np.uint8)[:, None]).resize((1080, 1920)))
    return im


def center(draw, lang, s, y, size, fill="white", w=886, stroke=2):
    while True:
        f = font(lang, size)
        if f.getlength(s) < w:
            break
        size -= 1
        if size < 32:
            raise ValueError("subtitle too long")
    draw.text(
        (534, y + 3),
        s,
        font=f,
        anchor="mm",
        fill=(6, 6, 8, 200),
        stroke_width=stroke + 1,
        stroke_fill=(6, 6, 8, 130),
    )
    draw.text((534, y), s, font=f, anchor="mm", fill=fill, stroke_width=stroke, stroke_fill=(0, 0, 0, 170))


def art(n, lang, key, lines, color, call, title):
    if key == "end":
        im = grad(False)
        d = ImageDraw.Draw(im)
        yy = 1004 if len(lines) == 2 else 1050
        for j, tx in enumerate(lines):
            center(d, lang, tx, yy + j * 90, 75, color if j else "white")
        d.rounded_rectangle((473, 1225, 595, 1230), 3, fill=color)
        for j, tx in enumerate(title.split("|")):
            center(d, lang, tx, 1300 + j * 72, 61, "#F5F4FC", 884, 1)
        center(d, lang, call, 1500, 62, color, 886, 1)
    elif key == "back":
        im = Image.new("RGBA", (1080, 1920))
        d = ImageDraw.Draw(im)
        f = font(lang, 43)
        ww = round(f.getlength(lines[0]))
        d.rounded_rectangle((68, 173, 68 + ww + 62, 257), radius=9, fill=(6, 8, 15, 206))
        d.rounded_rectangle((68, 173, 75, 257), radius=3, fill=color)
        d.text((97, 213), lines[0], anchor="lm", font=f, fill="white")
    else:
        im = grad(True)
        d = ImageDraw.Draw(im)
        for j, tx in enumerate(lines):
            center(d, lang, tx, 186 + j * 85, 71, color if j else "white")
    im.save("%02d_%s.png" % (n, key), compress_level=5)


def sound(k):
    path = Path("score%d.wav" % k)
    if path.exists():
        return
    s = 48000
    x = np.arange(4 * s) / s
    y = np.zeros((len(x), 2))
    root = [146.832, 164.8138, 196.0, 174.614][k]
    for j, (start, r, amp) in enumerate(
        [
            (0.12, 0.5, 0.17),
            (0.26, 1, 0.101),
            (0.285, 1.5, 0.060),
            (0.48, 2.0, 0.052),
            (0.705, 2.0 ** (15 / 12) if k in (0, 3) else 2 ** (16 / 12), 0.049),
            (1.065, 3, 0.03),
        ]
    ):
        t = np.maximum(0, x - start)
        for side in [0, 1]:
            f = root * r * (1 + (side - 0.5) * 0.0022)
            env = (1 - np.exp(-t * 65)) * np.exp(-t * (1.32 if j else 3.2))
            y[:, side] += (
                amp
                * env
                * (
                    np.sin(t * 2 * math.pi * f)
                    + 0.21 * np.sin(t * 2 * math.pi * f * 2.007)
                    + 0.07 * np.sin(t * 2 * math.pi * f * 3.008)
                )
            )
    y *= np.clip((3.49 - x[:, None]) / 0.62, 0, 1)
    with wave.open(str(path), "wb") as f:
        f.setnchannels(2)
        f.setsampwidth(2)
        f.setframerate(s)
        f.writeframes((y * 24500).astype("<i2").tobytes())
