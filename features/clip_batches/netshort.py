"""Read the same APP CPS catalog as the library. Never initialize its write ledger."""
from collections import defaultdict
from contextlib import closing
from functools import lru_cache
from pathlib import Path
import hashlib
import json
import re
import sqlite3
from urllib.parse import urlsplit

from ai_video_editing.catalog import environment_file, decode_key
from ai_video_editing.runtime import check, Fault, owner
from netshort.provider import Provider, ProviderError

PRODUCT = 3731
NAME = '麦芽社媒素材'
BOARDS = {'trending': '趋势榜', 'recommended': '推荐榜', 'new': '新剧榜'}
LOCALES = {
    'en_US': ('en', 'US'), 'es_ES': ('es', 'ES'), 'pt_PT': ('pt', 'PT'),
    'ja_JP': ('ja', 'JP'), 'th_TH': ('th', 'TH'), 'fr_FR': ('fr', 'FR'),
    'zh_TW': ('zh-tw', 'TW'), 'zh_CN': ('zh-cn', 'CN'), 'id_ID': ('id', 'ID'),
    'ar_AE': ('ar', 'AE'), 'tr_TR': ('tr', 'TR'), 'ms_MY': ('ms', 'MY'),
    'de_DE': ('de', 'DE'), 'hi_IN': ('hi', 'IN'), 'it_IT': ('it', 'IT'), 'ko_KR': ('ko', 'KR'),
}


def chart_settings(boards, count):
    check(isinstance(boards, list) and boards and all(isinstance(x, str) and x in BOARDS for x in boards),
          'boards', '请至少选择一个麦芽官网榜单')
    check(type(count) is int and count > 0, 'count', '请填写每剧制作条数，须为正整数')
    return dict(boards=[k for k in BOARDS if k in boards], board_count=count)


def binding_matches(item):
    drama, request = item['drama'], item['request']
    if drama['product'] != 'netshort' or drama['product_id'] != PRODUCT or drama.get('target_name') != NAME:
        return False
    cid, locale, code = decode_key(drama['source_key'], 'netshort')
    tid, sha = item['task_id'], item['sha256']
    sign = hashlib.sha256(f"ai-editor:youtube-material:v1/{tid}/{item['version']}/{sha}".encode()).hexdigest()
    return (bool(re.fullmatch(r'[1-9][0-9]{0,49}',cid)) and cid == drama['content_id'] == request['content_id']
            and code == drama['series_code'] and locale == drama['locale']
            and LOCALES.get(locale) == (request['language'],request['country'])
            and request['language'] == drama['language'] and request['country'] == drama['country']
            and bool(re.fullmatch(r'[a-f0-9]{64}',sha)) and sign == request['content_sign']
            and request['url'].endswith('/'+tid+'-'+sha+'.mp4'))


def permitted(actor):
    return actor.get('admin') or actor.get('netshort_library') is True


def authorize(sources, actor):
    from .recut_publish import actor_for, public_actor
    app = sources.cat.platform
    current = actor_for(app, owner(actor))
    check(app.has_module_permission(current, 'netshort_library'), 'netshort_access',
          '当前账号需要麦芽剧库权限', 403)
    user = dict(public_actor(current), netshort_library=True)
    sources.product(user, PRODUCT)
    return user


@lru_cache(maxsize=1)
def library():
    env = environment_file('/etc/default/netshort-cps')
    url, app, secret = (env.get('NETSHORT_' + k, '') for k in ('BASE_URL','CLIENT_ID','CLIENT_SECRET'))
    host = urlsplit(url)
    check(host.scheme == 'https' and host.hostname and host.hostname != 'open-test.netshortpay.com'
          and app and secret, 'netshort_config', '请检查 NetShort 正式应用配置', 503)
    bucket = hashlib.sha256(json.dumps([host.netloc.lower(), app]).encode()).hexdigest()[:24]
    return Library(Path('/mnt/data-disk/netshort/data') / bucket / 'library.sqlite3',
                   Provider(url.rstrip('/'), app, secret))


def project(data):
    locale = data.get('language')
    language, country = LOCALES.get(locale, ('',''))
    cid, number = str(data.get('shortPlayId') or ''), str(data.get('shortPlayLibraryRemark') or '')
    if not (re.fullmatch(r'[1-9][0-9]{0,49}', cid) and number and language and str(data.get('status')) == '1'):
        return None
    free = str(data.get('free_chapter_count') or '')
    return dict(cid=cid, series_code=number, language=language, locale=locale, country=country,
                title=str(data.get('shortPlayName') or cid), free=int(free) if free.isdecimal() else 0,
                cover=data.get('shortPlayCover') or '', description=data.get('shotIntroduce') or '',
                tags=data.get('tags') or [])


class Library:
    def __init__(self, path, provider):
        self.path, self.provider = path, provider

    def recent(self, languages):
        """Read the on-shelf catalog by locale, including smaller language pools."""
        rows = []
        try:
            with closing(sqlite3.connect(self.path.as_uri()+'?mode=ro', uri=True, timeout=4)) as db:
                db.execute('BEGIN')
                for locale, (lang, _) in LOCALES.items():
                    if lang not in languages:
                        continue
                    for sid, raw in db.execute("""SELECT story_id,data FROM catalog WHERE status=1 AND language=?
                        ORDER BY coalesce(json_extract(data,'$.publiced_at'),json_extract(data,'$.publishTime'),'') DESC,
                                 story_id DESC LIMIT 300""", (locale,)):
                        row = project(json.loads(raw))
                        if row and row['cid'] == str(sid) and row['locale'] == locale:
                            rows.append(row)
        except (sqlite3.Error, OSError, ValueError):
            raise Fault('netshort_catalog', '麦芽目录暂时不可用，请稍后再试', 503) from None
        return rows

    def chart_pool(self, boards, languages):
        """Take one read snapshot. A named series can be on several charts, never sum its quota."""
        pool, snapshots = {}, []
        try:
            with closing(sqlite3.connect(self.path.as_uri()+'?mode=ro', uri=True, timeout=4)) as db:
                db.execute('BEGIN')
                for board in boards:
                    latest = db.execute("""SELECT error FROM toplist_snapshots WHERE board=?
                                           ORDER BY day DESC LIMIT 1""", (board,)).fetchone()
                    good = db.execute("""SELECT attempted_at,items FROM toplist_snapshots
                                         WHERE board=? AND items IS NOT NULL ORDER BY day DESC LIMIT 1""",
                                      (board,)).fetchone()
                    rows = json.loads(good[1]) if good else []
                    info = dict(board=board, total=len(rows), matched=0, updated=good[0] if good else '',
                                error=latest[0] if latest else '暂无同步记录')
                    snapshots.append(info)
                    for item in rows:
                        sid = item['id']
                        match = db.execute("""SELECT data FROM catalog WHERE story_id=?
                                              AND language='en_US' AND status=1""", (sid,)).fetchone()
                        original = project(json.loads(match[0])) if match else None
                        if not original or original['cid'] != sid or original['locale'] != 'en_US':
                            continue
                        info['matched'] += 1
                        group = pool.setdefault(original['series_code'], dict(versions=[original], ranks={}))
                        group['ranks'].setdefault(board, item['position'])
                # Keep the exact ranked English edition. Only its own library code may supply translations.
                if not languages or any(lang != 'en' for lang in languages):
                    for number, group in pool.items():
                        for record in db.execute("""SELECT data FROM catalog WHERE status=1 AND language<>'en_US'
                                                   AND json_extract(data,'$.shortPlayLibraryRemark')=?""", (number,)):
                            version = project(json.loads(record[0]))
                            if version and version['series_code'] == number:
                                group['versions'].append(version)
        except (sqlite3.Error, OSError, KeyError, ValueError, TypeError):
            raise Fault('netshort_charts', '麦芽榜单快照暂不可用，请稍后重试或手动填写 ID', 503) from None
        matched = sum(s['matched'] for s in snapshots)
        return pool, dict(snapshots=snapshots, unique=len(pool), duplicates=matched-len(pool),
                          unavailable=sum(s['total'] for s in snapshots)-matched)

    def lookup(self, kind, ids):
        result = defaultdict(list)
        if not ids:
            return result
        # A shortPlayId identifies one language. A library number may have many versions.
        field = "json_extract(data,'$.shortPlayLibraryRemark')" if kind == 'resource' else 'story_id'
        sql = "SELECT story_id,data FROM catalog WHERE status=1 AND " + field
        sql += " IN (" + ','.join('?' for i in ids) + ") LIMIT 5001"
        try:
            with closing(sqlite3.connect(self.path.as_uri()+'?mode=ro', uri=True, timeout=4)) as db:
                for sid, data in db.execute(sql, ids):
                    row = project(json.loads(data))
                    if row and row['cid'] == str(sid):
                        result[row['series_code'] if kind == 'resource' else row['cid']].append(row)
        except (sqlite3.Error, ValueError, OSError):
            raise Fault('netshort_catalog', '麦芽目录暂时不可用，请稍后再试', 503) from None
        check(sum(map(len,result.values())) < 5001, 'size', '匹配版本过多，请分批预览')
        return result

    def exact(self, values):
        cid, locale, number = values
        rows = self.lookup('drama', [cid])[cid]
        check(len(rows)==1 and (rows[0]['locale'], rows[0]['series_code'])==(locale, number),
              'netshort_changed', '麦芽原剧已下架或语种、编号变化，请重新预览', 409)
        return rows[0]

    def episodes(self, values):
        row = self.exact(values)
        try:
            episodes = self.provider.episodes(row['cid'])
        except ProviderError as exc:
            raise Fault('netshort_episodes', '麦芽分集读取失败，请稍后重试', 502) from exc
        return [dict(name=row['title'], language=row['language'], number=int(e['order']), url=e['url'])
                for e in episodes if str(e.get('order','')).isdigit()
                and 1 <= int(e['order']) <= row['free'] and isinstance(e.get('url'), str)]

    def material(self, values, key):
        row = self.exact(values)
        return dict(product='netshort', product_id=PRODUCT, target_name=NAME, source_key=key,
                    content_id=row['cid'], series_code=row['series_code'], locale=row['locale'],
                    title=row['title'], country=row['country'], language=row['language'])
