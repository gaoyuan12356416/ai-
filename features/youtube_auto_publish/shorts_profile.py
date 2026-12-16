"""Build the two transparent identity layers for a single Shorts claim."""
from dataclasses import dataclass
from functools import lru_cache
import io
from pathlib import Path
import re
import time
import unicodedata

from PIL import Image, ImageDraw, ImageFont, ImageOps
import requests


FONT = Path(__file__).with_name("shorts_fonts") / "ChannelSans-Bold.ttf"
LANCZOS = getattr(Image, "Resampling", Image).LANCZOS
MAX_IMAGE = 6 * 1024 * 1024
CDN = re.compile(r"https://yt3\.(?:ggpht|googleusercontent)\.com/(?:ytc/)?[A-Za-z0-9_-]+(?:=[A-Za-z0-9_-]+)?")
CARD_TOP = 357


class ProfileError(ValueError):
    """Only this safe code may be sent to the workflow ledger."""
    def __init__(self, reason):
        self.code = "youtube_shorts_profile_" + reason
        super().__init__(self.code)


@dataclass(frozen=True)
class ChannelProfile:
    channel_id: str
    title: str
    handle: str
    avatar: bytes
    banner: bytes = b""


def _validate(channel_id, actual, title, handle):
    if (not isinstance(channel_id, str) or not re.fullmatch(r"UC[A-Za-z0-9_-]{22}", channel_id)
            or channel_id != actual):
        raise ProfileError("identity")
    if (not isinstance(title, str) or not title.strip() or len(title) > 200
            or not isinstance(handle, str) or len(handle) > 128 or (handle and not handle.startswith("@"))):
        raise ProfileError("incomplete")


def _download(session, url, kind, heartbeat):
    # CDN requests never receive OAuth headers, redirects, proxies or arbitrary hosts.
    if not isinstance(url, str) or len(url) > 2048 or not CDN.fullmatch(url):
        raise ProfileError(kind)
    for attempt in range(2):
        if heartbeat:
            heartbeat()
        try:
            deadline = time.monotonic() + 16
            with session.get(url, timeout=(4, 8), stream=True, allow_redirects=False) as response:
                if response.status_code == 200:
                    length = response.headers.get("Content-Length", "0")
                    if not str(length).isdecimal() or len(str(length)) > 12 or int(length) > MAX_IMAGE:
                        raise ProfileError(kind)
                    data = bytearray()
                    for chunk in response.iter_content(65536):
                        if time.monotonic() > deadline or len(data) + len(chunk) > MAX_IMAGE:
                            raise ProfileError(kind)
                        data.extend(chunk)
                    if data:
                        return bytes(data)
                elif response.status_code != 429 and response.status_code < 500:
                    raise ProfileError(kind)
        except (requests.RequestException, OSError):
            pass
        if not attempt:
            time.sleep(.35)
    raise ProfileError(kind)


def load_profile(channel_id, info, heartbeat=None):
    if not isinstance(info, dict) or not info:
        raise ProfileError("unavailable")
    if "error" in info:
        reason = info["error"]
        raise ProfileError(reason if reason in ("identity", "incomplete") else "unavailable")
    name, handle = info.get("name"), info.get("handle", "")
    _validate(channel_id, info.get("id"), name, handle)
    if not info.get("avatar") or not isinstance(info.get("banner"), str):
        raise ProfileError("incomplete")
    with requests.Session() as session:
        session.trust_env = False
        avatar = _download(session, info["avatar"], "avatar", heartbeat)
        banner = _download(session, info["banner"], "banner", heartbeat) if info["banner"] else b""
    return ChannelProfile(channel_id, name.strip(), handle, avatar, banner)


def _image(data, kind):
    try:
        if not data or len(data) > MAX_IMAGE:
            raise ProfileError(kind)
        with Image.open(io.BytesIO(data), formats=("JPEG", "PNG", "WEBP")) as im:
            if im.width * im.height > 16_000_000 or min(im.size) < 32:
                raise ProfileError(kind)
            return ImageOps.exif_transpose(im).convert("RGB")
    except (OSError, Image.DecompressionBombError, SyntaxError, TypeError, ValueError):
        raise ProfileError(kind) from None


def _photo(layer, source, x, y, w, h, radius, *, banner=False):
    # Leave small side margins around the central mobile area of a TV banner.
    # Pre-cropped strips only need a fit.
    if banner and source.width / source.height < 2.4:
        width = source.width * .625
        height = width * h / w
        left, top = (source.width-width)/2, (source.height-height)/2
        image = source.resize((w, h), LANCZOS, (left, top, left+width, top+height))
    else:
        image = ImageOps.fit(source, (w, h), LANCZOS)
    mask = Image.new("L", (w*4, h*4))
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, w*4-1, h*4-1), radius*4, fill=255)
    layer.paste(image, (x, y-CARD_TOP), mask.resize((w, h), LANCZOS))


@lru_cache(maxsize=32)
def _font(size):
    return ImageFont.truetype(str(FONT), size)


def _clean(value):
    return " ".join("".join(c for c in unicodedata.normalize("NFC", value)
                            if unicodedata.category(c) not in {"Cc", "Cs"}
                            and not 0x202a <= ord(c) <= 0x202e).split())


def _lines(value, width, size):
    """One or two balanced lines. Prefer word boundaries over breaking a word."""
    font = _font(size)
    if font.getlength(value) <= width:
        return [value]
    breaks = [i for i in range(1, len(value)) if value[i].isspace()]
    if not breaks:
        breaks = [i for i in range(1, len(value)) if not unicodedata.category(value[i]).startswith("M")]
    if not breaks:
        return [value]
    i = min(breaks, key=lambda j: max(font.getlength(value[:j].strip()), font.getlength(value[j:].strip())))
    return [value[:i].strip(), value[i:].strip()]


def _label(layer, value, x, center, width, height, size, color):
    # Use ink bounds, including Thai combining marks and accents. Keep full
    # account names whenever possible; very long strings get a visible ellipsis.
    font = _font(size)
    if font.getlength(value) > width*1.65:
        while len(value) > 1 and font.getlength(value + "…") > width*1.65:
            value = value[:-1].rstrip()
        value += "…"
    left, top, right, bottom = font.getbbox(value)
    if right <= left or bottom <= top:
        raise ProfileError("incomplete")
    ink = Image.new("RGBA", (right-left, bottom-top))
    ImageDraw.Draw(ink).text((-left, -top), value, font=font, fill=color)
    ink.thumbnail((width, height), LANCZOS)
    layer.alpha_composite(ink, (x if x is not None else 331-ink.width//2, round(center-CARD_TOP-ink.height/2)))


def cards(channel_id, profile):
    """Return feed and profile layers using the SAME verified avatar and handle."""
    if not isinstance(profile, ChannelProfile):
        raise ProfileError("unavailable")
    _validate(channel_id, profile.channel_id, profile.title, profile.handle)
    title, handle = _clean(profile.title), _clean(profile.handle)
    if not title:
        raise ProfileError("incomplete")
    avatar = _image(profile.avatar, "avatar")
    feed, home = (Image.new("RGBA", (640, 440)) for _ in range(2))
    _photo(feed, avatar, 78, 627, 68, 68, 34)
    _photo(feed, avatar, 544, 709, 42, 42, 10)
    _label(feed, handle or title, 174, 660, 333, 38, 31, "white")
    if profile.banner:
        banner = _image(profile.banner, "banner")
        _photo(home, banner, 65, 374, 532, 146, 12, banner=True)
        _photo(home, avatar, 66, 545, 96, 96, 48)
        x, width, center, size = 184, 405, 580, 39
    else:
        # An unbranded channel has a taller centered profile, no invented art.
        _photo(home, avatar, 253, 379, 156, 156, 78)
        x, width, center, size = None, 510, 599, 42
    lines = _lines(title, width, size)
    # Leave the lower-right corner clear for the moving link arrow.
    center += 5 if not handle else 0
    for i, line in enumerate(lines):
        y = center + 45*(i-(len(lines)-1)/2)
        safe = (340 if x else 388) if y > 600 else width
        _label(home, line, x, y, safe, 42, size, "#101012")
    if handle:
        _label(home, handle, x, center+40+(len(lines)-1)*23, 311, 30, 25, "#353539")
    return feed, home
