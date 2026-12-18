from contextlib import contextmanager
import os
from pathlib import Path
from common import LANG, load, save, sha, require
from cards import sound, art, colors
from splice import produce, normalize
from audit import audit


def split_title(text):
    if len(text) <= 28:
        return text
    i = min(
        (k for k, c in enumerate(text) if c == " "),
        key=lambda k: abs(k - len(text) / 2),
        default=len(text) // 2,
    )
    return text[:i].strip() + "|" + text[i:].strip()


@contextmanager
def working(p):
    previous = Path.cwd()
    try:
        os.chdir(p)
        yield
    finally:
        os.chdir(previous)


def timeline(cut):
    """Position titles on real story frames. Never add a time cue to a linear opening."""
    stamps = []
    for e, a, b in cut["cold"] + cut["body"]:
        overlay = None
        if not stamps:
            overlay = ["hook", min(150, round((b - a) * 25))]
        elif len(stamps) == 1 and cut["cold"] and cut["transition"] in ("label", "soft"):
            overlay = ["back", 48]
        stamps.append([e, a, b, overlay])
    return stamps


def render(row, cut, root, folder, tag, num):
    lang, country, earlier, cta = LANG[row["lang_id"]]
    key = int(sha(row["sid"] + cut["angle"])[:8], 16)
    tone = key % 4
    stamps = timeline(cut)
    ep, _, stop = cut["body"][-1]
    spec = dict(
        n=1,
        rank=1,
        name=row["name"],
        sid=row["sid"],
        tag=tag,
        pay=row["pay"],
        lang=lang,
        country=country,
        hook=cut["hook"],
        close=cut["close"],
        desc=cut["angle"],
        # The out point is exclusive. Start the card on the displayed reaction,
        # never on an earlier expression or a subtitle which already cleared.
        end=[ep, (round(stop * 25) - 1) / 25],
        list=stamps,
        structure=cut["structure"],
        transition=cut["transition"],
        tone=tone,
        file=f"{tag}_{num:02}_{row['sid']}_{lang}.mp4",
    )
    folder.mkdir(parents=True, exist_ok=True)
    if not (folder / "r01").exists():
        (folder / "r01").symlink_to((root / "r01").resolve(), target_is_directory=True)
    previous = load(folder / "plan.json")
    require(not previous or previous == cut, "revision mismatch")
    save(folder / "plan.json", cut)
    with working(folder):
        for label, copy in [("hook", cut["hook"]), ("back", earlier), ("end", cut["close"])]:
            if label == "back" and cut["transition"] not in ("label", "soft"):
                continue
            art(1, lang, label, copy.split("|"), colors[key % len(colors)], cta, split_title(row["name"]))
        sound(tone)
        if not Path("cut01.json").exists():
            produce(spec)
        require(load("cut01.json")["spec"] == spec, "different render target")
        normalize(1)
        return audit(1)
