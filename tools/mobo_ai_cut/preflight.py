"""Advisory, source-timed evidence for planning edits. No review decisions here."""

import functools
import logging
import subprocess

from common import load, require

FPS = 25
W, H = 144, 256
LOG = logging.getLogger(__name__)


def windows(source):
    """Map consecutive free footage at frame precision, including the cut margins."""
    runs, offset, start = [], 0, 0
    episodes = source["episodes"]
    edges = []
    for ep in episodes:
        length = round(ep["dur"] * FPS)
        edges.append((offset, offset + length, ep["ep"]))
        for lo, hi in sorted(ep.get("black", [])):
            a = offset + max(0, min(length, round(lo * FPS)))
            b = offset + max(0, min(length, round(hi * FPS)))
            if b <= a:
                continue
            if a > start:
                runs.append((start, a))
            start = max(start, b)
        offset += length
    if start < offset:
        runs.append((start, offset))
    result = []
    for a, b in sorted(runs, key=lambda pair: pair[0] - pair[1])[:5]:
        left = next((e, (a - x) / FPS) for x, y, e in edges if x <= a < y)
        right = next((e, (b - x) / FPS) for x, y, e in edges if x < b <= y)
        result.append(dict(begin=left, end=right, seconds=(b-a)/FPS,
                           margin_over_600=(b-a-600*FPS)/FPS))
    return result


def problems(cut, mark):
    """Use output frame counts to locate the original episode pair, including flashbacks."""
    sections = cut["cold"] + cut["body"]
    position = 0
    by_frame = {r["frame"]: r for r in mark.get("seams", [])}
    result = []
    for left, right in zip(sections, sections[1:]):
        position += round(left[2]*FPS) - round(left[1]*FPS)
        item = by_frame.get(position)
        if item and (item["problem"] != "none" or sum(item["scores"]) < 12 or min(item["scores"]) < 3):
            result.append(dict(out_ep=left[0], out_sec=left[2], in_ep=right[0], in_sec=right[1],
                               problem=item["problem"], fact=item["fact"][:180], fix=(item.get("fix") or "")[:180]))
    return result


def repair_base(rejected):
    """One safe near miss with a complete plan. Never transplant approval or scores."""
    candidates = []
    for plan, mark in rejected.get("feedback", []):
        if (not plan or not isinstance(mark, dict) or mark.get("safe") is not True
                or not mark.get("sha") or not mark.get("fix") or not mark.get("rubric")):
            continue
        if not any(r.get("sha") == mark["sha"] for r in rejected.get("reviews", [])):
            continue
        if sum(mark["rubric"]) >= 85 and mark.get("opening_coherent") is True:
            candidates.append((plan, mark))
    return max(candidates, key=lambda p: sum(p[1]["rubric"]), default=None)


@functools.lru_cache(maxsize=512)
def _summary(path, stamp):
    record = load(path)
    base = repair_base(record)
    hints = []
    for plan, mark in record.get("feedback", []):
        if plan and isinstance(mark, dict) and mark.get("safe") is True:
            hints.extend(problems(plan, mark))
    return (sum(base[1]["rubric"]) if base else 0), hints


def summary(path):
    try:
        return _summary(path, path.stat().st_mtime_ns)
    except (OSError, ValueError, KeyError, TypeError, IndexError) as exc:
        LOG.warning("No repair evidence for %s: %s", path.name, type(exc).__name__)
        return 0, []


def shared_hints(folder, plan, row):
    """Only the same recommended resource. Never copy another language's timeline."""
    seen = {}
    for candidate in plan:
        if candidate["resource"] != row["resource"] or candidate["sid"] == row["sid"]:
            continue
        path = folder / "rejects" / (candidate["sid"] + ".json")
        if not path.exists():
            continue
        for hint in summary(path)[1]:
            key = (hint["out_ep"], hint["in_ep"], hint["problem"])
            if key not in seen:
                seen[key] = dict(out_ep=key[0], in_ep=key[1], problem=key[2],
                                 example=hint["fact"][:105], versions=set())
            seen[key]["versions"].add(candidate["sid"])
    entries = [dict(item, versions=len(item["versions"])) for item in seen.values()]
    return sorted(entries, key=lambda x: -x["versions"])[:6]


def overlap(tail, head):
    """Estimate a replay at an episode boundary using moving picture sequences.

    A static close-up or a single similar frame isn't evidence of replay. Even
    a strong match is a hint only: subtitles, dialogue and acting need review.
    """
    import numpy as np
    a, b = np.asarray(tail, dtype="float32"), np.asarray(head, dtype="float32")
    matches = []
    for n in range(5, min(len(a),len(b))+1):
        diff = np.abs(a[-n:] - b[:n]).reshape(n, -1).mean(axis=1)
        if diff.mean() > 6 or diff.max() > 12:
            continue
        travel = np.abs(a[-n:] - a[-n]).reshape(n, -1).mean(axis=1).max()
        if travel >= 9 and travel > 3 * diff.mean():
            matches.append((float(diff.mean()), n))
    if not matches:
        return 0
    best, size = min(matches)
    if any(abs(n-size) > 2 and d < best + 1.2 for d, n in matches):
        return 0
    return size


def _frames(movie, length, frame, entering):
    # Show both sides of a proposed trim, including frames omitted from the draft.
    count = min(50, length)
    first = max(0, min(length-count, frame - (10 if entering else 40)))
    raw = subprocess.run([
        "ffmpeg", "-v", "error", "-nostdin", "-threads", "2", "-ss", str(first/FPS),
        "-i", str(movie), "-an", "-filter_threads", "1", "-vf", f"scale={W}:{H}:flags=area",
        "-frames:v", str(count), "-fps_mode", "passthrough", "-pix_fmt", "rgb24",
        "-threads", "1", "-f", "rawvideo", "pipe:1",
    ], stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True, timeout=45).stdout
    require(len(raw) == W*H*3*count, "incomplete boundary frames")
    return first, raw


def _page(src, ep, length, start, stop, dest):
    from PIL import Image, ImageDraw, ImageFont
    from pathlib import Path

    font = Path("/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf")
    font = ImageFont.truetype(str(font), 15) if font.exists() else ImageFont.load_default()
    with Image.open(src.with_suffix(".jpg")) as original:
        top = original.height
        sheet = Image.new("RGB", (10*W, top+10*(H+23)), "#0c1923")
        sheet.paste(original, (0,0))
    pen = ImageDraw.Draw(sheet)
    pen.text((780, 12), f"EP {ep}   IN {start/FPS:.2f}   OUT {stop/FPS:.2f} (exclusive)",
             fill="white", font=font)
    stride = W*H*3
    signatures = []
    for section, (frame, entering) in enumerate(((start,True),(stop,False))):
        first, raw = _frames(src, length, frame, entering)
        segment = []
        for i in range(len(raw)//stride):
            pos = i+first
            tile = Image.frombytes("RGB", (W,H), raw[i*stride:(i+1)*stride])
            x, y = (i%10)*W, top+(5*section+i//10)*(H+23)
            sheet.paste(tile, (x,y+23))
            edge = "IN" if pos==start else "LAST" if pos==stop-1 else ""
            bg = "#b1430a" if edge else "#136450" if start<=pos<stop else "#4f5361"
            pen.rectangle((x,y,x+W-1,y+22), fill=bg)
            pen.text((x+3,y+1), f"{pos/FPS:.2f} {edge}", font=font, fill="white")
            if start <= pos < stop:
                thumb = tile.crop((12,24,W-12,174)).convert("L").resize((18,24))
                segment.append(list(thumb.tobytes()))
        signatures.append(segment)
    sheet.save(dest, quality=88)
    require(dest.stat().st_size <= 5242880, "oversized source evidence")
    return signatures


def boundary_pages(root, source, plan):
    """One page per selected body episode, retaining its original overview."""
    body = {ep:(a,b) for ep,a,b in plan["body"]}
    focus = sorted(set(body) | {e for e,_,_ in plan["cold"]})
    episodes = {e["ep"]:e for e in source["episodes"]}
    pages, overlaps, previous = [], [], None
    for ep in focus:
        src = root / "r01" / ("e%02d.mp4" % ep)
        dest = root / ("edges-%02d.jpg" % ep)
        if ep not in body:
            pages.append(src.with_suffix(".jpg"))
            continue
        a, b = (round(t*FPS) for t in body[ep])
        page = src.with_suffix(".jpg")
        try:
            head, tail = _page(src, ep, round(episodes[ep]["dur"]*FPS), a, b, dest)
            page = dest
            if previous and previous[0]+1 == ep:
                size = overlap(previous[1], head)
                if size:
                    overlaps.append(dict(pair=[ep-1,ep], frames=size, check_in=(a+size)/FPS))
            previous = (ep, tail)
        except (OSError, ValueError, subprocess.SubprocessError, ImportError) as exc:
            LOG.warning("Source edge preview e%d: %s", ep, type(exc).__name__)
            previous = None
        pages.append(page)
    return pages, overlaps
