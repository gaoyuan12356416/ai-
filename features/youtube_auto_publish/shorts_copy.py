"""A code is a server fact, never a model output."""
import json
import logging
import os
import re
import subprocess
import sys
import time
from pathlib import Path

LOG = logging.getLogger(__name__)
TITLE_TEMPLATE = '【{code}】👈The Key To Full Series Right Here!'
DESCRIPTION_PREFIX = '🔍 【{code}】'

PROMPT = """Use the supplied drama title and synopsis only as story data.
Return one JSON line with exactly these fields:
{"id":"shorts","question":"...","tags":["...","..."],"keywords":["...","...","...","..."]}
Write every public word in the requested drama language. Ask ONE short, natural
question about a concrete choice in the story, on one line, without a preamble.
Do not include a title, synopsis, hook, or any other prose. Avoid spoilers and
invented facts. Give 2 or 3 local plot or relationship tags without spaces and
4 to 6 related search phrases. No links, navigation, codes, placeholders, hash
signs, emoji, brands, brackets or mentions. The application handles formatting."""
ERRORS = {'empty':'缺少剧情简介', 'format':'生成结果格式不符', 'length':'文案长度不符',
          'unsafe':'文案包含不允许的内容', 'busy':'生成服务繁忙', 'timeout':'生成超时',
          'provider':'生成服务异常', 'runtime':'文案服务调用失败'}


def texts(cfg,code,material,preview=False,language=None,draft=None):
    """One formatter for previews, AI drafts and both template fallback paths."""
    from features.social_trends import LOCALES, locale, select
    lang = locale(language or material.get("language"))
    info = LOCALES.get(lang, {})
    draft = draft or {}
    # The source title and synopsis are private matching inputs, never public paragraphs.
    result = select('youtube',lang,material.get('macro_name') or '',material.get('macro_desc') or '',
                    draft.get("tags"),draft.get("keywords"))
    paragraphs = [DESCRIPTION_PREFIX.format(code=code)]
    question = (draft.get('question') or info.get('question','')).strip().lstrip("💬 ")
    if question:
        paragraphs.append("💬 "+question)
    if info.get("steps"):
        paragraphs.append("\n".join(mark+" "+line.replace("{code}",code)
                                   for mark,line in zip(("▶️","①","②","③"),info["steps"])))
    if result["tags"]:
        paragraphs.append(" ".join("#"+tag for tag in result["tags"]))
    return {'title':TITLE_TEMPLATE.format(code=code),'description':'\n\n'.join(paragraphs),
            'tags':result['keywords'],'tag_info':{k:result[k] for k in ('market','matched','source','language')}}


def _draft(query):
    # Only the installed story-copy service chooses the provider and grants capacity.
    env = {k:v for k,v in os.environ.items() if k in
           ('HOME','USER','PATH','LANG','CODEX_HOME','STORY_COPY_ROOT','STORY_COPY_CODEX','SSL_CERT_FILE')}
    env["STORY_COPY_TIMEOUT_SECONDS"]="100"
    try:
        resp = subprocess.run([sys.executable,'-B',str(Path(__file__).resolve())],
                              cwd='/opt/story-copy/current',input=json.dumps(query),
                              encoding='utf-8',capture_output=True,timeout=135,env=env,check=True)
        item = json.loads(resp.stdout)
    except subprocess.TimeoutExpired:
        return {'error':'timeout'}
    except (OSError,subprocess.SubprocessError):
        return {'error':'runtime'}
    except ValueError:
        return {'error':'format'}
    return item if isinstance(item,dict) else {'error':'format'}


def _validate(item,code):
    question = item.get('question')
    if (item.get('id')!='shorts' or not isinstance(question,str)
            or not question.strip().lstrip('💬 ') or len(question.strip().splitlines())!=1
            or not isinstance(item.get('tags'),list) or not isinstance(item.get('keywords'),list)):
        return 'format'
    if len(question)>200:
        return 'length'
    for word in [question]+item['tags']+item['keywords']:
        if (not isinstance(word,str) or re.search(r'[{}<>@#＃【】\x00]|https?://|www\.',word,re.I)
                or re.search(r'(?<![A-Z0-9])'+re.escape(code)+r'(?![A-Z0-9])',word,re.I)):
            return 'unsafe'
    return ''


def generate(cfg,code,material,language):
    language = language or material.get('language')
    backup = texts(cfg,code,material,language=language)
    if cfg['ai_copy'] != 'general':
        return dict(backup,source='template')
    query = {'id':'shorts','title':material.get('macro_name') or '',
             'synopsis':(material.get('macro_desc') or '')[:3600],'language':language}
    failure = 'empty'
    if query['synopsis'].strip():
        for attempt in range(2):
            item = _draft(query)
            failure = item.get('error') if 'id' not in item else ''
            if failure and (not isinstance(failure,str) or failure not in ERRORS):
                failure = 'provider'
            failure = failure or _validate(item,code)
            if not failure:
                result = texts(cfg,code,material,language=language,draft=item)
                return dict(result,source='ai')
            LOG.warning('Shorts copy material=%s attempt=%d error=%s',material.get('id',''),attempt+1,failure)
            if failure not in ('format','length','unsafe'):
                break
            query['correction'] = 'Previous response failed '+failure+'. Return one JSON line. Only one short question, tags and search phrases.'
    return dict(backup,source='fallback',error=failure,reason='AI 文案'+ERRORS[failure]+'，已使用同语种备用问题和标签')


def _run(generator,request):
    for attempt in range(3):
        result = []
        try:
            generator.run_request(PROMPT,request,result.append,{})
        except generator.provider_gate.Deferred as wait:
            # Brief contention can clear without making another model request.
            delay = wait.until-time.time()
            if attempt==2 or wait.reason not in ('busy','spacing') or delay>3:
                return {'error':'busy'}
            time.sleep(max(0,delay)+.05)
            continue
        except generator.ProviderError as exc:
            return {'error':'busy' if exc.rate_limited else 'provider'}
        except Exception:
            return {'error':'provider'}
        return result[0] if len(result)==1 else {'error':'format'}


if __name__ == '__main__':
    sys.path.insert(0,os.getcwd())
    from features.story_copy import generator
    print(json.dumps(_run(generator,sys.stdin.read())))
