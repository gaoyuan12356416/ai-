"""Add one panel to both installed social pages, preserving the rest of each live build."""
import hashlib
import re
from pathlib import Path

STATIC=Path(__file__).resolve().parents[2]/'static'


def panel():
    html=(STATIC/'social-analytics.html').read_text(encoding='utf8')
    start=html.index('<section id="tt-landing"')
    end=html.index('</section>',start)+10
    return (html[start:end].replace('tt-','yt-').replace('TikTok','YouTube').replace('href="/tt"','href="/yt"')
            .replace('TT 账号','YouTube 频道').replace('具体帖子','具体视频')
            .replace('历史查找请求没有随请求记录入口标记。','只核对 2284 站点带有 YouTube 中间页出站标识的安装和收入，普通视频外链不计入。'))


def assets(html,js):
    # Bind to the *installed* social page instead of replacing it with an older branch.
    if 'id="yt-landing"' not in html:
        assert html.count('<section id="tt-landing"')==1
        after=html.index('</section>',html.index('<section id="tt-landing"'))+10
        html=html[:after]+'\n      '+panel()+html[after:]
        html=html.replace('</head>','  <link rel="stylesheet" href="/yt-landing-report.css?v=1">\n</head>')
        html=html.replace('<script src="/social-analytics.js?', '<script src="/yt-landing-report.js?v=1"></script><script src="/social-analytics.js?')
        html=html.replace('<span id="scope-label">','<a href="#yt-landing" id="yt-jump" hidden>查看 YouTube 中间页</a><span id="scope-label">')
    if 'window.YTLandingReport' not in js:
        for op in ['clear()','load(applied, denied)']:
            marker='window.TTLandingReport?.'+op+';'
            assert js.count(marker)==1,op
            js=js.replace(marker,marker+'\n    window.YTLandingReport?.'+op+';')
    output={'social-analytics.js':js}
    for ext in ('js','css'):
        content=(STATIC/('tt-landing-report.'+ext)).read_text(encoding='utf8')
        if ext=='js':
            content=(content.replace("platforms.includes('tiktok')","platforms.includes('youtube')")
                     .replace('TTLandingReport','YTLandingReport').replace('TT中间页','YouTube中间页')
                     .replace("group='day', term=''","group='variant', term=''")
                     .replace("  const cuts = new Map();","  el('view').value='outcomes';\n  const cuts = new Map();")
                     .replace('仅比较可关联到版本的访问与操作','总览和分版都仅统计可关联到版本的访问与操作')
                     .replace('归属到帖','归属到视频').replace('panel.hidden=true;',"""el('jump').hidden=panel.hidden=true;""")
                     .replace('panel.hidden=false;',"""el('jump').hidden=panel.hidden=false;"""))
        output['yt-landing-report.'+ext]=content.replace('tt-','yt-')
    for name,data in output.items():
        version=hashlib.sha256(data.encode()).hexdigest()[:12]
        html,n=re.subn('(/'+re.escape(name)+r'\?v=)[^"]*',lambda m:m[1]+version,html)
        assert n==1,name
    assert 'id="yt-jump"' in html
    return dict(output,**{'social-analytics.html':html})
