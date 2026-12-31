"""Read only channel languages from the publisher's existing account and Page snapshots."""
import json
import os
from pathlib import Path
import subprocess
import sys

X_CODE = """
from features.x_auto_posts.x_sidecar import XPostAutoBridgeClient
from features.x_auto_posts.repositories import canonical_language, SourceDataError
import os, json, sys, collections
c = XPostAutoBridgeClient(os.environ['X_POST_AUTOMATION_INTERNAL_URL'], os.environ['X_POST_AUTO_INTERNAL_TOKEN'])
accounts = c.accounts()
items = {}
for row in accounts:
    if row.get('publish_eligible'):
        try: items[str(row['id'])] = canonical_language(row.get('drama_language'))
        except (ValueError, KeyError, SourceDataError): continue
print(json.dumps([dict(collections.Counter(items[a] for a in set(map(str,ids)) if a in items)) for ids in json.load(sys.stdin)]))
"""

FB_CODE = """
import os, json, sys, collections
import pymysql
from features.fb_auto_posts.repositories import PagePoolRepository, ReadOnlyMySQL
from features.fb_auto_posts.languages import page_language
def connect():
    e = os.environ
    return pymysql.connect(host=e['FB_AUTO_MYSQL_HOST'], port=int(e['FB_AUTO_MYSQL_PORT']),
          user=e['FB_AUTO_MYSQL_USER'], password=e['FB_AUTO_MYSQL_PASSWORD'],
          database=e['FB_AUTO_MYSQL_DATABASE'],charset='utf8mb4',connect_timeout=8, read_timeout=25,autocommit=True)
repo=PagePoolRepository(ReadOnlyMySQL(connect, schema=os.environ['FB_AUTO_MYSQL_DATABASE']))
result=[]
for groups,admin,uid in json.load(sys.stdin):
    pages=repo.list_pages(groups,is_admin=admin,owner_user_id=uid)
    result.append(dict(collections.Counter(page_language(p.language) for p in pages if p.eligible_token_count>0)))
print(json.dumps(result))
"""


def distribution(lane, groups):
    if lane == 'tt':
        from collections import Counter
        from features.tt_auto_posts.client import TT_AUTO_ADMIN_PREFIX, request_admin, TTAutoPostAdminClientError
        from .recut_publish import transport
        from .sources import code
        try:
            accounts = request_admin("GET", TT_AUTO_ADMIN_PREFIX+"/accounts", environ=transport(lane))['accounts']
        except TTAutoPostAdminClientError as exc:
            raise RuntimeError('TikTok account languages unavailable') from exc
        languages = {str(a.get('source_account_id') or a.get('account_id')):code(a.get('drama_language'))
                     for a in accounts if a.get('publish_eligible') and a.get('settings_ready')}
        return [dict(Counter(languages[k] for k in set(map(str,ids)) if languages.get(k))) for ids in groups]
    service = {'fb':'fb-auto-post-service', 'x':'x-tag-auto'}[lane]
    pid = subprocess.check_output(['systemctl','show',service,'-p','MainPID','--value'],text=True,timeout=8).strip()
    process = Path('/proc') / pid
    env = dict(PATH=os.defpath, LANG='C.UTF-8')
    for kv in (process/'environ').read_bytes().decode().split(chr(0)):
        k, _, v = kv.partition('=')
        if k in ('X_POST_AUTOMATION_INTERNAL_URL','X_POST_AUTO_INTERNAL_TOKEN') or k.startswith('FB_AUTO_MYSQL_'):
            env[k] = v
    r = subprocess.run([sys.executable, '-B','-c', X_CODE if lane=='x' else FB_CODE],
            cwd=(process/'cwd').resolve(strict=True), env=env, input=json.dumps(groups), text=True,
            capture_output=True, timeout=45)
    if r.returncode:
        raise RuntimeError(lane+' account language snapshot unavailable')
    return json.loads(r.stdout)
