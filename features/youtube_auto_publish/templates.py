"""The approved UI's single-brace templates and existing YouTube URL contract."""
import re
from features.drama_synthesis.core import build_long_url


class WorkflowError(ValueError):
    def __init__(self, code, message, status=400):
        self.code, self.message, self.status = code, message, status
        super().__init__(message)


DEFAULT_DESCRIPTION = 'Watch more exciting short dramas on DramaWave. Subscribe for more stories!'
TOKENS = re.compile(r'\{+[^{}\r\n]*\}+')
FIELDS = {'url': 'macro_url', 'desc': 'macro_desc', 'name': 'macro_name', 'm_url': 'macro_m_url', 'm_code': 'macro_m_code'}


def long_url(material):
    if material.get('promotion_provider') == 'moboreels':
        # An explicit Moboreels story ID must never be reused as a DramaWave ID.
        return ''
    if material.get('attribution'):
        return str(material.get('long_url') or '')
    try:
        return build_long_url(str(material.get('source_job_id') or material.get('link_job_id') or ''), str(material.get('content_id') or ''))
    except Exception:
        return ''


def has_link_source(material):
    if material.get('promotion_provider') == 'moboreels':
        return False
    if material.get('source_job_id'):
        return bool(long_url(material))
    content_id = str(material.get('content_id') or '').strip()
    return material.get('drama_status') == 'matched' and 0 < len(content_id) <= 256


def render(template, material, field, *, allow_unresolved=False):
    if not isinstance(template, str):
        raise WorkflowError('invalid_template', '发布文案必须为文本')
    if len(template.encode('utf-8')) > 16000:
        raise WorkflowError('template_too_long', '文案模板过长')
    def replace(match):
        token = match.group(0)
        key = token[2:-2] if token in ('{{m_url}}', '{{m_code}}') else token[1:-1]
        if key not in FIELDS or (key in ('m_url', 'm_code') and token != '{{' + key + '}}'):
            raise WorkflowError('unknown_macro', '仅支持 {url}、{desc}、{name}、{{m_url}}、{{m_code}} 宏参数')
        if allow_unresolved:
            return token
        if key == 'url' and material.get('promotion_provider') == 'moboreels':
            raise WorkflowError('macro_source_missing', 'Moboreels 素材请使用 {{m_url}}，不能与旧 {url} 链接混用', 409)
        value = str(material.get(FIELDS[key]) or '').strip()
        if not value or (key == 'url' and not (long_url(material) or (material.get('attribution') and material.get('link_job_id') and material.get('content_id')))):
            raise WorkflowError('macro_source_missing', '素材缺少 %s 的值或有效剧集关联' % token, 409)
        return value
    value = TOKENS.sub(replace, template).strip()
    if field != 'comment' and not value:
        raise WorkflowError('required_text', '请填写视频标题和描述')
    limit = {'title': 100, 'description': 5000, 'comment': 1000}[field]
    size = len(value.encode('utf-8')) if field == 'description' else len(value)
    if size > limit:
        raise WorkflowError('text_too_long', '替换后的%s超过 %d %s' % ({'title':'标题','description':'描述','comment':'首评'}[field], limit, '字节' if field == 'description' else '字符'))
    return value
