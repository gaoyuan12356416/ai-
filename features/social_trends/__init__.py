"""Local, read-only tag selection. No network calls on a publishing path."""
import json
import logging
import os
from pathlib import Path
import re
import time
import unicodedata as ud

LOG = logging.getLogger(__name__)
CACHE = Path(os.environ.get("SOCIAL_TRENDS_DIR", "/mnt/data-disk/social-trends"))
TTL = {"youtube": 48*3600, "tt": 4*86400, "x": 4*3600, "fb": 12*3600}
LOCALES = {}
for line in Path(__file__).with_name("locales.txt").read_text(encoding="utf8").splitlines():
    key, geo, slug, terms, question, *steps = line.split("|")
    LOCALES[key] = dict(geo=geo, slug=slug, terms=terms.split(","), question=question, steps=steps)

# A genre needs plot evidence, even if it is the #1 query. Keep format terms separate.
GENRES = {
    "es": {"fantasía medieval": "viking|medieval|reino|castillo", "viaje en el tiempo": "viaj.{0,12}tiempo|al pasado",
           "venganza": "veng|traici", "amor imposible": "amor prohibido|amor imposible", "millonario": "millonari"},
    "fr": {"romance fantastique": "quatre princes|mari.{0,40}autre monde|amour.{0,30}magie",
           "série fantastique": "autre monde|magie|fantastique|loup.garou", "quatre princes": "quatre princes",
           "vengeance": "venge|trahi", "mariage": "mariage|épo[uü]s|mariée"},
    "id": {"kakak sahabat": "kakak.{0,15}sahabat|sahabat.{0,18}kakak", "cinta online": "foto.{0,70}online|cinta online|kencan daring",
           "kisah cinta": "cinta|romantis|memikat|pacar|kekasih|mendekati", "drama romantis": "cinta|memikat|romantis|kekasih|pacar",
           "balas dendam": "dendam|dikhianati", "identitas palsu": "menyamar|foto orang lain"},
    "ru": {"зомби апокалипсис": "зомби", "сериалы про зомби": "зомби", "фантастика": "зомби|апокалипсис|магич|другой мир",
           "предательство": "преда(ли|тель|ла|л )", "любовь": "влюб|любов"},
    "th": {"รักที่สายเกินไป": "ลมหายใจสุดท้าย|สายเกินไป", "ละครครอบครัว": "ครอบครัว|ลูกสาว|ลูกชาย|สามี|ภรรยา",
           "ละครเศร้า": "จากไป|เสียชีวิต|ลมหายใจสุดท้าย", "ละครดราม่า": "ความลับ|ทรยศ|ทิ้ง|จากไป", "แก้แค้น": "แก้แค้น"},
    "en": {"revenge": r"\brevenge|betray", "billionaire": "billionaire", "second chance": "second chance|reborn",
           "werewolf": "werewol|wolf pack", "secret identity": "disguise|hidden identity|secret identity", "love story": r"\blove\b|romance"},
    "pt": {"vingança": "vingança|traição", "romance": "amor|casamento|romance", "bilionário": "bilionári"},
    "ja": {"復讐劇": "復讐|裏切", "恋愛ドラマ": "恋愛|結婚|初恋", "転生": "転生|生まれ変わ"},
    "ko": {"복수극": "복수|배신", "로맨스": "사랑|결혼|로맨스", "재벌": "재벌"},
    "de": {"liebesgeschichte": "liebe|heirat", "rache": "rache|verraten"},
    "ar": {"انتقام": "انتقام|خيانة", "قصة حب": "الحب|تحب|يحب|زواج"},
    "zh-tw": {"復仇": "復仇|背叛", "重生": "重生|轉世", "甜寵": "甜寵|寵妻"},
    "pl": {"zemsta": "zemst|zdrad", "historia miłosna": "miłoś|zakoch"},
}
SCRIPTS = {"ja": "HIRAGANA KATAKANA CJK", "zh": "CJK", "ko": "HANGUL", "th": "THAI",
           "ru": "CYRILLIC", "uk": "CYRILLIC", "ar": "ARABIC", "hi": "DEVANAGARI", "el": "GREEK", "bn": "BENGALI"}
BLOCK = {"shorts", "youtubeshorts", "dramawave", "fyp", "foryou", "viral", "trending", "tiktok",
         "foryoupage", "reels", "facebook", "twitter", "youtube", "parati", "pourtoi", "xyzbca"}
ENGLISH = re.compile(r"shortdrama|minidrama|dramaseries|shortfilm|shortseries|lovestory|billionaire|revenge|"
                     r"fantasyromance|romancedrama|mystery|familydrama|secre(t|ts)$|hiddenidentity|love$|plotwist|plottwist")

def locale(value):
    k = str(value or "").lower().strip().replace("_", "-")
    if k in ("zh-hant", "zh-tw", "zh-hk", "zh-mo"):
        return "zh-tw"
    k = k.split("-")[0]
    return {"jp":"ja","kr":"ko","in":"id","fil":"tl","tw":"zh-tw","cn":"zh","vn":"vi","ua":"uk"}.get(k,k)

def fold(s):
    return "".join(ch for ch in ud.normalize("NFC", s.casefold()) if ud.category(ch)[0] in "LMN")

def hashtag(s):
    return "".join(part[:1].upper()+part[1:] for part in re.split(r"[\s_-]+", s.lstrip("#")) if part)

def local(s, lang):
    if not isinstance(s, str) or not 2 <= len(s) <= 64 or fold(s) in BLOCK:
        return False
    if any(not (c=="_" or ud.category(c)[0] in "LMN") for c in s):
        return False
    scripts = SCRIPTS.get(lang.split("-")[0], "LATIN").split()
    letters = [ud.name(c,"") for c in s if c.isalpha()]
    return (len(letters)>=2 and all(any(name.startswith(t) for t in scripts) for name in letters)
            and (lang=="en" or not ENGLISH.search(fold(s))))

def read_feed(platform, lang):
    if platform not in TTL or lang not in LOCALES:
        return [], "none"
    file = CACHE / platform / (lang+".json")
    try:
        data = json.loads(file.read_text(encoding="utf8"))
        if (data["lang"]!=lang or data["platform"]!=platform or data["geo"]!=LOCALES[lang]["geo"]
                or not 0 <= time.time()-data["as_of"] <= TTL[platform]):
            return [], "expired"
        return [r["word"] for r in data["ranked"][:400] if isinstance(r["word"],str) and r["score"]>0], data["source"]
    except FileNotFoundError:
        return [], "missing"
    except (KeyError, TypeError, ValueError, OSError, AttributeError) as exc:
        LOG.warning("tag cache %s/%s %s",platform,lang,type(exc).__name__)
        return [], "invalid"

def select(platform, language, title, plot, proposed=(), keywords=()):
    """Use a ranked subset of words supported by the locale, format or this story.
    Never inject untrusted trending text into the model, or copy an unmatched trend.
    """
    lang = locale(language)
    info = LOCALES.get(lang,{})
    typed = GENRES.get(lang,{})
    formal = [t for t in info.get("terms",[]) if t not in typed]
    if lang=="fr":
        formal = [t for t in formal if t!="drama en francais"]
    facts = (str(title or "")+" "+str(plot or ""))[:6400].casefold()
    themes = [word for word,pattern in typed.items() if re.search(pattern, facts)]
    def allowed(words):
        if not isinstance(words, (list,tuple)):
            return []
        return [s.strip().lstrip("#") for s in words[:16] if isinstance(s,str) and
                not re.search(r"[^\w \-\u0300-\u036f\u0e00-\u0e7f\u0900-\u097f\u0980-\u09ff\u064b-\u065f]",s.strip().lstrip("#"))
                and local(hashtag(s.strip().lstrip("#")),lang)]
    # Topic terms from other locales must not leak through a mixed-language draft.
    foreign = {fold(t) for other,cfg in LOCALES.items() if other!=lang for t in cfg["terms"]}
    foreign -= {fold(t) for t in info.get("terms",[])}
    suggested = [s for s in allowed(proposed) if fold(s) not in foreign]
    phrases = [s for s in allowed(keywords) if fold(s) not in foreign]
    eligible = {fold(t):t for t in formal+themes+suggested+phrases}
    # The unaccented spelling is metadata only.
    if lang=="fr":
        eligible.pop("dramaenfrancais",None)
        suggested=[w for w in suggested if fold(w)!="dramaenfrancais"]
        phrases=[w for w in phrases if fold(w)!="dramaenfrancais"]
    ranking, source = read_feed(platform,lang)
    picked = []
    for raw in ranking:
        term = raw.strip().lstrip("#")
        k = fold(term)
        if k in foreign or (lang=="fr" and k=="dramaenfrancais"):
            continue
        if k in eligible:
            picked.append(eligible[k])
        elif (len(k)>=4 and local(term,lang) and not k.isdigit() and
              re.search(r"(?<!\w)"+re.escape(term.casefold())+r"(?!\w)", facts)):
            picked.append(term)
    # At most two search-driven tags. Reserve space for a distinctive plot or character.
    def unique(words):
        seen=set()
        for word in words:
            k=fold(word)
            if k and k not in seen and local(hashtag(word),lang):
                seen.add(k)
                yield word
    ranked = list(unique(picked))
    story = list(unique(themes+suggested+phrases))
    base = list(unique(formal))
    first = ranked[:2] or (base[:1] if platform=="youtube" or not story else story[:1])
    special = [s for s in story if fold(s) not in {fold(w) for w in base+first}]
    # When two topical queries lead, reserve the third slot for the video format.
    if len(first)==2 and all(w in themes for w in first):
        special=base+special
    public = list(unique(first+special+story+base))[:3]
    # Keep FB/X/TT captions short enough for existing platform-specific fitters.
    if platform=="x" and len(public)>2:
        public = list(unique(first[:1]+special+public))[:2]
    tags = [hashtag(w) for w in public]
    background = []
    if platform=="youtube":
        spelling = ["drama en francais"] if lang=="fr" else []
        for word in unique(public+ranked+spelling+phrases+themes+base+story):
            if len(background)>=9:
                break
            background.append(word)
        name = " ".join(str(title or "").split())
        if (2<=len(name)<=95 and not re.search(r"[@#<>{}【】]|https?://|www\.",name,re.I)
                and fold(name) not in {fold(t) for t in background}
                and local(fold(name)[:64],lang)):
            background.insert(0,name)
        while sum(len(w)+1+2*(" " in w) for w in background)>490:
            background.pop()
    return dict(tags=tags, keywords=background, market=info.get("geo",""), language=lang,
                source=source if ranked else "story", matched=[w for w in ranked if hashtag(w) in tags],
                feed=source)

def adapt(platform, task, proposed=()):
    plot = task.get("facts") or {}
    if isinstance(plot,dict):
        plot=" ".join(str(t or "") for t in plot.values())
    return select(platform,task.get("language"),task.get("title"),plot,proposed)
