"""Only complete MP4 variants in the matching, authorized preview player."""
from html.parser import HTMLParser
import json
import re
from urllib.parse import urlsplit, parse_qs
import requests


class PreviewError(Exception):
    pass


class StopBatch(PreviewError):
    pass


class Frames(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []

    def handle_starttag(self, tag, attrs):
        if tag == "iframe":
            link = dict(attrs).get("src") or ""
            u = urlsplit(link)
            if (u.scheme == "https" and u.netloc in {"business.facebook.com", "www.facebook.com"}
                    and u.path == "/ads/api/preview_iframe.php"):
                self.links.append(link)


def players(body):
    for match in re.finditer(r'"videoMediaData"\s*:\s*(?=\{|\[)', body):
        try:
            data, _ = json.JSONDecoder().raw_decode(body, match.end())
        except ValueError:
            continue
        if isinstance(data, dict):
            data = [data]
        if isinstance(data, list):
            yield from (x for x in data if isinstance(x, dict))


def direct(link):
    if not isinstance(link, str):
        return False
    u = urlsplit(link)
    return (u.scheme == "https" and u.hostname and u.netloc == u.hostname
            and u.hostname.endswith((".fbcdn.net", ".cdninstagram.com"))
            and u.path.lower().endswith(".mp4") and not u.fragment
            and not {"bytestart", "byteend", "range"}.intersection(parse_qs(u.query)))


def preview(ad, expected, token):
    r = requests.get("https://graph.facebook.com/v25.0/"+ad+"/previews",
                     params={"ad_format": "MOBILE_FEED_STANDARD", "fields": "body"},
                     headers={"Authorization": "Bearer "+token},
                     timeout=(8, 45), allow_redirects=False)
    data = r.json()
    code = (data.get("error") or {}).get("code")
    if code in (4, 17, 32, 190, 613, 80000, 80004) or r.status_code in (401, 429):
        raise StopBatch("Account authorization or quota error "+str(code or r.status_code))
    if r.status_code != 200 or code:
        raise PreviewError("No authorized ad preview, code "+str(code or r.status_code))
    frames = Frames()
    for item in data.get("data", []):
        frames.feed(item.get("body", ""))
    if not frames.links:
        raise PreviewError("No supported mobile-feed preview")
    found = {}
    for url in dict.fromkeys(frames.links):
        resp = requests.get(url, timeout=(8, 40), allow_redirects=False)
        if resp.status_code != 200:
            raise PreviewError("Preview page unavailable, HTTP "+str(resp.status_code))
        for player in players(resp.content.decode("utf-8", "replace")):
            vid = str(player.get("videoID", ""))
            if (str(player.get("adID")) != ad or player.get("isPlayable") is not True
                    or not re.fullmatch("[1-9][0-9]{4,22}", vid) or (expected and vid != expected)):
                continue
            for quality in ("HD", "SD"):
                link = player.get("videoURI"+quality)
                if direct(link):
                    found.setdefault(vid, {}).setdefault(quality, (link, float(player.get("playbackDuration") or 0)/1000))
    if len(found) != 1:
        raise PreviewError("No unique playable MP4 for this ad/video pair")
    vid, variants = next(iter(found.items()))
    for quality in ("HD", "SD"):
        if quality in variants:
            url, seconds = variants[quality]
            yield vid, quality, url, seconds


def media_size(url):
    with requests.get(url, headers={"Range": "bytes=0-79", "Accept-Encoding": "identity"},
                      stream=True, timeout=(8, 25), allow_redirects=False) as r:
        if r.status_code == 429:
            raise StopBatch("Download quota exceeded")
        if r.status_code not in (200, 206) or r.headers.get("Content-Type", "").split(";")[0] != "video/mp4":
            raise PreviewError("Preview MP4 unavailable, HTTP "+str(r.status_code))
        length = int(r.headers.get("Content-Range", r.headers.get("Content-Length", "0")).split("/")[-1])
        if length <= 0 or b"ftyp" not in next(r.iter_content(80), b""):
            raise PreviewError("No complete MP4 identified")
        return length
