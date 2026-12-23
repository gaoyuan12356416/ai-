"""Render only arm B from the live original template, including on every catalog refresh."""
import json
import re
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

STATIC = Path(__file__).parent


def bundle():
    return b'\n'.join((STATIC / f).read_bytes() for f in ('onelink.js', 'clip.js', 'client.js'))


def render(original, asset, cfg):
    row = {k:cfg['row'][k] for k in ('l','pid','stid','gld','lb','sub5','tp')}
    dest = urlsplit(row['l'])
    if (cfg['source']!='https://www.dramawavew2a.com/ads/101/2250/view' or
            str(row['stid'])!='2250' or row['tp']==1 or not row['pid'] or
            dest.scheme!='https' or dest.netloc!='dramawave.onelink.me' or dest.fragment or
            not re.fullmatch(r'/[\w-]+(?:/[\w-]*)?',dest.path) or
            set(parse_qs(dest.query,keep_blank_values=True)) -
            {'is_retargeting','af_reengagement_window','af_inactivity_window','af_click_lookback'}):
        raise ValueError('Unexpected TT OneLink settings')
    matches = re.findall(r'<script type="application/json" id="copy">(.*?)</script>',original,re.S)
    if len(matches)!=1 or original.count('data-arm="a"')!=1:
        raise ValueError('Unexpected TT layout')
    content = json.loads(matches[0])
    content['ttClip'] = dict(source=cfg['source'],row=row)
    payload = json.dumps(content,ensure_ascii=False,separators=(',',':')).replace('<',r'\u003c')
    html,n = re.subn(r'(?<=<script src=")/tt-discovery-assets/discover\.[a-f0-9]{16}\.js(?=" defer>)',asset,original)
    if n!=1 or not re.fullmatch('/tt-discovery-assets/clip[.][a-f0-9]{16}[.]js',asset):
        raise ValueError('Unexpected TT script')
    return html.replace('data-arm="a"','data-arm="b"',1).replace(matches[0],payload,1)
