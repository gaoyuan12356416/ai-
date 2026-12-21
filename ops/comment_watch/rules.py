"""Offline link recognition. No fetches or DNS requests to commenter-controlled hosts."""
import html
import ipaddress
import re
import unicodedata
from pathlib import Path
from urllib.parse import urlsplit, parse_qs

TLD = frozenset(row.lower() for row in Path(__file__).with_name("tlds.txt").read_text('ascii').splitlines() if not row.startswith('#'))
# Only hosts evidenced by publisher receipts or the channel's official link.
INITIAL = """ai.yingliangads.com
eng.moboreels.com
gy.g2flow.com
page.dramabravo.com
page.herewedrama.com
play.dramabreeze.com
share.socialkit.media
share.sparkgigs.com
short.inbeidou.ai
stream.dramarelax.com
www.dramawavew2a.com
www.shorts.autos""".split()

def clean(text):
    s = unicodedata.normalize("NFKC", html.unescape(text or ""))
    return re.sub(r"[\u00ad\u200b-\u200f\u202a-\u202e\u2060\ufeff]", "", s).replace("。", ".").replace("｡", ".")

def canonical(host):
    host = clean(host).strip().rstrip(".").lower()
    try:
        return ipaddress.ip_address(host).compressed
    except ValueError:
        pass
    try:
        host = host.encode("idna").decode("ascii")
    except UnicodeError:
        return ""
    if len(host) > 253 or "." not in host or not all(
            re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", s) for s in host.split(".")):
        return ""
    return host

def allowlist(text):
    result = set()
    for raw in re.split(r"[\s,，;；]+", text.strip()):
        if not raw:
            continue
        name = canonical(raw)
        if not name or name.rsplit(".", 1)[-1] not in TLD:
            raise ValueError("请输入完整域名，不带协议、端口或路径。请检查 " + raw[:80])
        result.add(name)
    return sorted(result)

def allowed(host, names):
    return any(host == name or host.endswith("." + name) for name in names)

# Match explicit URLs before bare hosts. The whole authority is parsed, including userinfo.
EXPLICIT = re.compile(r"""(?i)(?:(?:https?|ftp):|(?<![:/]))//[^\s<>"'，、。！？（）【】]+""")
BARE = re.compile(r"(?i)(?<![a-z0-9_@.-])(?:[a-z0-9\u0080-\uffff][a-z0-9\u0080-\uffff-]{0,62}\.)+(?:xn--[a-z0-9-]{2,60}|[a-z]{2,63}|[^\W\d_]{2,32}|\d{1,3})(?![\w-])")
WRAPPERS = {"l.facebook.com": "u", "lm.facebook.com": "u", "l.messenger.com": "u",
            "www.youtube.com": "q", "youtube.com": "q", "m.youtube.com": "q"}

def target(link, depth=0):
    try:
        u = urlsplit(link.replace("\\","/"))
        host = canonical(u.hostname or "")
        key = WRAPPERS.get(host)
        if key and depth < 3 and (key == "u" or u.path.rstrip("/") == "/redirect"):
            dest = parse_qs(u.query).get(key, [""])[0]
            if dest.startswith(("http://","https://","//")):
                return target(dest, depth+1)
        return host
    except (ValueError, UnicodeError):
        return ""

def domains(text):
    memo=text or ""
    # Do not mistake paths, platform redirect parameters, email or media placeholders for extra hosts.
    found = set()
    def extract(m):
        token = m.group().rstrip('.,!;:?)»”’')
        host = target(token)
        if host:
            found.add(host)
        return " "
    text = re.sub(r"[。，、；！？【】《》“”\u2600-\u27bf\ufe0f\U0001f000-\U0001faff]", " ", text or "")
    text = clean(text)
    # A commenter can put a bare link right after an official URL and its path.
    # Keep punctuation inside a URL unless it separates two links.
    def separator(m):
        next_host = BARE.match(text, m.end())
        if EXPLICIT.match(text, m.end()) or (next_host and text[next_host.end():next_host.end()+1] != "@"):
            return " "
        return m.group()
    text = re.sub(r"[,;|]", separator, text)
    text = EXPLICIT.sub(extract, text)
    text = re.sub(r"[\w.+%-]+@[\w.-]+", " ", text)
    text = re.sub(r"(?i)(?<=\w)(/|\?|#|:\d{1,5}\b)[^\s,;|，、]*", r"\1 ", text)
    text = re.sub(r"[^\w.\-@/?#:]+", " ", text)
    for m in BARE.finditer(text):
        host = canonical(m.group())
        if not host:continue
        suffix=host.rsplit(".",1)[-1]
        ip=bool(re.fullmatch(r"\d+(\.\d+){3}",host))
        if suffix not in TLD and not ip:continue
        path=bool(re.match(r"(?:[/?#]|:\d+)",text[m.end():]))
        # Dot-separated episode numbers and punctuation within ordinary sentences
        # are not links. Explicit URL schemes, paths and link attachments still count.
        if ip and not path:continue
        if not path and re.fullmatch(r"(?i)(?:nice|wow|good|great|next|yes|pls|plz)\.(?:next|art|movie|lol)",text.strip()):continue
        embedded=bool(text[:m.start()].strip() or text[m.end():].strip(' .'))
        # Bare word.word in prose is often just a missing space. A path, a
        # standalone line, an explicit link cue, or a platform link still wins.
        if embedded and not path and host.count('.')==1 and len(text.split())>=2:
            label=host.split('.')[0]
            word_suffix=suffix in ('am','as','at','au','be','by','ci','de','do','es','eu','il','im','in','is','it','la','ma','me','my','na','ni','no','pt','se','si','so','to','us','va','one','now','next','jetzt','you','how','day','life','love','man','dog','dad','mom','men','today','lol','end','best','top','plus','live')
            cue=re.search(r'(?i)(?:\b(?:link|url|site|web|telegram|enlace|lien|watch|click|visit|http|www|tautan|telegrm|website|full|download)\b|链接|网址|👉|👇|🌐)',memo)
            single=any(s.strip(' ,;.!?:()').lower()==m.group().lower() for s in memo.splitlines())
            # In running prose the large set of dictionary-word TLDs includes
            # e.g. .film, .final and .next. Require URL evidence for these words.
            if (word_suffix or suffix in ('army','kg','pa','tk','movie','art','film','final')) and label not in ('t','m','wa','fb','bit','youtu') and not cue and not single:
                if label.isdigit() or not re.search(r"[\d-]",m.group()):continue
        found.add(host)
    return found
