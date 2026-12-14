"""Duration and caption contracts for optional promotion tutorials."""

import re

CODE_GUIDE = "code_guide_v1"
CODE_GUIDE_600S = "code_guide_600s"
CODE_GUIDE_180S = "code_guide_180s"
CODE_GUIDE_TEMPLATES = frozenset((CODE_GUIDE, CODE_GUIDE_600S, CODE_GUIDE_180S))
CODE_GUIDE_NET_SECONDS_CEIL = 18  # 17.5 s of tutorial, no overlap with the source.

# Preserve the original opt-in key for saved templates. Both named variants
# use the source length of their corresponding legacy tutorial.
SOURCE_LIMITS = {
    "tutorial_outro_600s": 580, "tutorial_outro_180s": 180,
    CODE_GUIDE: 580, CODE_GUIDE_600S: 580, CODE_GUIDE_180S: 180,
}
OUTPUT_LIMITS = {
    "tutorial_outro_600s": 600, CODE_GUIDE: 600, CODE_GUIDE_600S: 600,
    CODE_GUIDE_180S: 180 + CODE_GUIDE_NET_SECONDS_CEIL,
}

# The approved 11.766667-second outro overlaps the source by 0.9 seconds.
# Account duration limits and the catalog's source durations are whole seconds.
OUTRO_NET_SECONDS_CEIL = 11


def guide_caption_template(text):
    """Keep a single copyable code line, preserving the rest of the author's text."""
    # The create form defaults to "{desc} {code}". Move that trailing token
    # to the first line. Keep intentional inline references such as "Type {code}".
    text = re.sub(r"(?m)^[ \t]*\{desc\}[ \t]+\{code\}[ \t]*$", "{desc}", text)
    lines = [line for line in text.splitlines()
             if not re.fullmatch(r"\s*(?:🔍\s*)?(?:【\s*\{code\}\s*】|\{code\})\s*", line)]
    return ("🔍 【{code}】\n" + "\n".join(lines).strip()).rstrip()


def guide_fields(caption, username):
    matched = re.match(r"^🔍 【([A-Z0-9]{4})】(?:\n|$)", caption)
    if not matched:
        raise ValueError("剧码引导需要文案首行包含有效的四位剧码")
    handle = str(username or "").strip().lstrip("@")
    return {"code": matched[1], "handle": handle if re.fullmatch(r"[A-Za-z0-9._]{1,50}", handle) else ""}
