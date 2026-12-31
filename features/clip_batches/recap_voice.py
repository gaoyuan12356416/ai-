"""Per-drama narration. Provider locales are distinct from the catalog's language codes."""
import re

from ai_video_editing.smart_common import require

# Locale, male and female neural voices, narration units/min before the template's speed factor.
# Keep the approved English reference (711 words in 216.57 seconds).
PROFILES = {
    "en": ("en-US", "Guy", "Jenny", 711 * 60 / 216.57),
    "zh": ("zh-CN", "Yunxi", "Xiaoxiao", 285),
    "zh-cn": ("zh-CN", "Yunxi", "Xiaoxiao", 285),
    "zh-tw": ("zh-TW", "YunJhe", "HsiaoChen", 285),
    "ja": ("ja-JP", "Keita", "Nanami", 310),
    "ko": ("ko-KR", "InJoon", "SunHi", 300),
    "th": ("th-TH", "Niwat", "Premwadee", 570),
    "es": ("es-ES", "Alvaro", "Elvira", 172),
    "pt": ("pt-BR", "Antonio", "Francisca", 165),
    "fr": ("fr-FR", "Yves", "Yvette", 170),
    "de": ("de-DE", "Christoph", "Tanja", 148),
    "it": ("it-IT", "Diego", "Isabella", 165),
    "id": ("id-ID", "Ardi", "Gadis", 148),
    "vi": ("vi-VN", "NamMinh", "HoaiMy", 245),
    "ru": ("ru-RU", "Dmitry", "Svetlana", 145),
    "ar": ("ar-SA", "Hamed", "Zariyah", 145),
    "tr": ("tr-TR", "Ahmet", "Emel", 138),
    "hi": ("hi-IN", "Madhur", "Swara", 160),
    "tl": ("fil-PH", "Angelo", "Blessica", 150),
    "bn": ("bn-IN", "Bashkar", "Tanishaa", 150),
    "ms": ("ms-MY", "Osman", "Yasmin", 150),
    "pl": ("pl-PL", "Marek", "Zofia", 145),
    "nl": ("nl-NL", "Maarten", "Colette", 155),
    "ro": ("ro-RO", "Emil", "Alina", 155),
    "hu": ("hu-HU", "Tamas", "Noemi", 138),
    "cs": ("cs-CZ", "Antonin", "Vlasta", 150),
    "el": ("el-GR", "Nestoras", "Athina", 150),
    "uk": ("uk-UA", "Ostap", "Polina", 145),
    "sv": ("sv-SE", "Mattias", "Sofie", 150),
    "bg": ("bg-BG", "Borislav", "Kalina", 150),
    "da": ("da-DK", "Jeppe", "Christel", 150),
    "nb": ("nb-NO", "Finn", "Pernille", 150),
    "he": ("he-IL", "Avri", "Hila", 150),
    "fa": ("fa-IR", "Farid", "Dilara", 150),
    "ta": ("ta-IN", "Valluvar", "Pallavi", 125),
    "te": ("te-IN", "Mohan", "Shruti", 125),
    "ur": ("ur-PK", "Asad", "Uzma", 150),
}

CHARACTER_LANGS = {"zh", "zh-cn", "zh-tw", "ja", "ko", "th"}
SCRIPT = {
    "zh": r"[一-鿿]", "ja": r"[ぁ-ヿ一-鿿]", "ko": r"[가-힣]", "th": r"[ก-๛]",
    "ar": r"[\u0600-\u06ff]", "hi": r"[\u0900-\u097f]", "bn": r"[\u0980-\u09ff]",
    "el": r"[Α-ω]", "he": r"[א-ת]", "ta": r"[\u0b80-\u0bff]", "te": r"[\u0c00-\u0c7f]",
}
for alias, lang in {"zh-cn":"zh", "zh-tw":"zh", "fa":"ar", "ur":"ar"}.items():
    SCRIPT[alias] = SCRIPT[lang]
for lang in ("ru", "uk", "bg"):
    SCRIPT[lang] = r"[А-яЁёІіЇїЄє]"


def units(text, language):
    if language in CHARACTER_LANGS:
        return sum(c.isalnum() for c in text)
    return len(text.split())


def valid_line(text, language):
    # Thai commonly omits final punctuation. Do not require ASCII letters or punctuation.
    return (bool(re.search(SCRIPT.get(language, r"[a-zA-ZÀ-ž]"), text))
            and (language == "th" or bool(re.search(r"""[.!?…。！？؟۔।]["'”’»」』）)]*$""", text))))


def voice_name(language, gender):
    require(language in PROFILES and gender in ("female", "male"),
            "speech_language", "未能根据剧集语言和剧情选定旁白，请检查该剧版本", 422)
    locale, male, female, _ = PROFILES[language]
    return locale + "-" + (female if gender == "female" else male) + "Neural"


def fragments(text, language):
    """Subtitle tokens with offsets into the original text, including punctuation."""
    if language not in CHARACTER_LANGS:
        return [m.start() for m in re.finditer(r"\S+", text)]
    # Do not start a line on punctuation, a vowel mark or a combining accent.
    return [i for i, c in enumerate(text) if c.isalnum()]
