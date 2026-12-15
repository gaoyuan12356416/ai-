"""A code is a server fact, never a model output."""
import json
import os
import re
import subprocess
import sys
from pathlib import Path

PROMPT = """Write a YouTube Shorts title and short description for the supplied language.
Use only facts from the synopsis. Use a hook about an actual character or event.
Invite the audience to open THIS channel's profile, tap the first link and enter the
on-screen code. No URLs, usernames, numeric code, mentions, braces, markup or links.
The system supplies the code separately. End with #Shorts. Return exactly one compact
JSON line {"id":"shorts","title":"...","description":"..."}, title <= 88 characters, description <= 900."""


def texts(cfg,code,material,preview=False):
    def expand(value):
        value = re.sub(r'^\s*(?:🔍\s*)?【?\{code\}】?\s*','',value)
        return re.sub(r'\{(desc|name|code)\}',lambda m:fields[m.group(1)],value).strip()
    fields = dict(desc=material.get('macro_desc') or '',name=material.get('macro_name') or '',code=code)
    title = expand(cfg['title_template']) or fields['name']
    body = expand(cfg['caption_template'])
    title = title.replace('\n',' ').replace('\r',' ')
    if len(title)>93 and '{url}' not in title:
        title = title[:92]+'…'
    return {'title':'【'+code+'】 '+title,'description':'🔍 【'+code+'】\n'+body}


def generate(cfg,code,material,language):
    backup = texts(cfg,code,material)
    if cfg['ai_copy'] != 'general':
        return backup
    try:
        query = {'title':material['macro_name'],'synopsis':material['macro_desc'][:3600],'language':language}
        if not query['synopsis'].strip():
            raise ValueError()
        # The installed story-copy service owns throttling and provider selection.
        safe_env = {k:v for k,v in os.environ.items() if k in
                    ('HOME','USER','PATH','LANG','CODEX_HOME','STORY_COPY_ROOT','STORY_COPY_CODEX','SSL_CERT_FILE')}
        safe_env["STORY_COPY_TIMEOUT_SECONDS"]="100"
        resp = subprocess.run([sys.executable,'-B',str(Path(__file__).resolve())],
                              cwd='/opt/story-copy/current',input=json.dumps(query),
                              text=True,capture_output=True,timeout=150,env=safe_env,check=True)
        item = json.loads(resp.stdout)
        title,body = item['title'].strip(),item['description'].strip()
        if not title or len(title)>93 or not body or len(body)>1400 or re.search(r'[{}<>@【】]|https?://|www\.',title+body):
            raise ValueError()
        return texts(dict(title_template=title,caption_template=body),code,material)
    except (OSError,ValueError,AttributeError,KeyError,TypeError,subprocess.SubprocessError):
        return dict(backup,reason='AI 文案暂不可用，已使用模板备用文案')


if __name__ == '__main__':
    sys.path.insert(0,os.getcwd())
    from features.story_copy import generator
    result = []
    generator.run_request(PROMPT,sys.stdin.read(),result.append,{})
    if len(result)!=1 or result[0].get('id')!='shorts':
        raise ValueError('no_draft')
    print(json.dumps(result[0]))
