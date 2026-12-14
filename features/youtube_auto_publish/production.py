"""Freeze the selected video treatment with the source, before dispatch."""
from .templates import WorkflowError

COMMENT = 'comment_guide'
LANGUAGES = frozenset('en es fr de pt it id ms tr vi ru pl ro cs zh-cn zh-tw ko ja th hi ar fil'.split())
ALIASES = {'jp':'ja', 'kr':'ko', 'in':'id', 'vn':'vi', 'tl':'fil', 'zh':'zh-cn', 'cn':'zh-cn',
           'zh-hant':'zh-tw', 'zh-hk':'zh-tw', 'zh-hans':'zh-cn', 'tw':'zh-tw', 'br':'pt'}


def selection(value):
    if value not in ('', 'original', COMMENT):
        raise WorkflowError('invalid_production_template', '请选择有效的制作模板')
    return COMMENT if value == COMMENT else ''


def language(source, fallback=''):
    for item in (source, fallback):
        code = str(item or '').strip().lower().replace('_', '-')
        if not code:
            continue
        code = ALIASES.get(code, code)
        if code in LANGUAGES:
            return code
        short = code.split('-')[0]
        if short in LANGUAGES:
            return short
    return 'en'
