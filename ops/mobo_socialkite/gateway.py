"""A dedicated Mobo KOC client for SocialKite. No caller-controlled upstream transport."""
import datetime as dt
import json
import re
import threading
import time
import uuid
from collections import OrderedDict
from types import SimpleNamespace

from features.moboreels_library.provider import ProviderClient
from features.moboreels_library.media_sources import profile_link
from ledger import Ledger

ACTIONS = {
    'getlist': ('status story_id story_name lang_id channel begin_time end_time page_index page_size '
                'local_type audio_type holder_type').split(),
    'recommend': ['query_date', 'page_index', 'page_size'],
    'getepislist': ['story_id', 'lang_id'],
    'addplatformaccount': ['nickname', 'platform_type', 'platform_link', 'star_user_id'],
    'getcodeinfo': ['story_id', 'star_user_id', 'star_name'],
    'getorder': 'begin_time end_time code story_id status page_index page_size'.split(),
    'getadlist': 'date page_index page_size'.split(),
}
CATALOG_FIELDS = ('story_id story_name c_name channel_text introduce img_src lang_id is_full_text baiduLink '
                  'baiduLinkCode publish_time is_show local_type local_type_text audio_type audio_type_text '
                  'holder_type holder_text payepisfrom').split()
RECOMMEND_FIELDS = ('story_id story_name lang_id recommend_time recommend_reason recommend_remark '
                    'recommend_grade tags sort').split()
ORDER_FIELDS = ('ref_order_id status_text code story_id story_name amount project_type coo_order_status '
                'create_time').split()
AD_FIELDS = ('ad_time', 'project_type', 'code', 'amount')


class Invalid(ValueError):
    pass


class Upstream(Exception):
    pass


def check(body, name, lo, hi):
    if type(body.get(name)) is not int or not lo <= body[name] <= hi:
        raise Invalid('参数错误 '+name)


def text(body, name, maximum):
    value = body.get(name)
    if not isinstance(value, str) or not 0 < len(value) <= maximum or value.strip() != value or not value.isprintable():
        raise Invalid('参数错误 '+name)


def parse(action, raw):
    if not isinstance(raw, dict) or set(raw) - set(ACTIONS[action]) - {'project_type'}:
        raise Invalid('只接受该接口约定的 JSON 字段')
    body = dict(raw)
    body.setdefault('project_type', 2)
    check(body, 'project_type', 2, 2)
    if 'page_index' in ACTIONS[action]:
        body.setdefault('page_index', 1)
        body.setdefault('page_size', 10)
        check(body, 'page_index', 1, 10**8)
        check(body, 'page_size', 1, 100)
    if action in ('getepislist', 'getcodeinfo') or 'story_id' in body:
        text(body, 'story_id', 64)
        if not re.fullmatch('[0-9]+', body['story_id']):
            raise Invalid('请传入 Mobo 剧目 ID 字符串')
    if action == 'getlist':
        if 'status' in body:
            check(body, 'status', 0, 2)
        if 'story_name' in body:
            text(body, 'story_name', 255)
        for name in ('lang_id', 'channel', 'local_type', 'audio_type', 'holder_type'):
            if name in body:
                check(body, name, 0, 2147483647)
        for name in ('begin_time', 'end_time'):
            if name in body:
                check(body, name, 10**12, 10**13-1)
    elif action == 'getepislist':
        check(body, 'lang_id', 0, 2147483647)
    elif action == 'addplatformaccount':
        check(body, 'platform_type', 1, 4)
        text(body, 'star_user_id', 32)
        text(body, 'nickname', 255)
        text(body, 'platform_link', 2048)
        try:
            body['platform_link'] = profile_link(body['platform_type'], body['platform_link'])
        except ValueError:
            raise Invalid('platform_link 须为对应平台的 HTTPS 主页地址')
    elif action == 'getcodeinfo':
        text(body, 'star_user_id', 32)
        text(body, 'star_name', 255)
    elif action == 'getorder':
        body.setdefault('status', 0)
        check(body, 'status', -1, 1)
        for name in ('begin_time', 'end_time'):
            check(body, name, 10**12, 10**13-1)
        if not 0 < body['end_time'] - body['begin_time'] < 31 * 86400000:
            raise Invalid('查询时段须在 31 天内')
        if 'code' in body:
            text(body, 'code', 64)
    elif action in ('recommend', 'getadlist'):
        field = 'date'
        if action == 'recommend':
            field = 'query_date'
            if field not in body:
                # Use the same default calendar day as the Moboreels catalog tools.
                body[field] = dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).date().isoformat()
        text(body, field, 10)
        try:
            if dt.date.fromisoformat(body[field]).isoformat() != body[field]:
                raise ValueError
        except ValueError:
            raise Invalid(field+' 需要 YYYY-MM-DD')
    return body


def pick(row, keys):
    return {k: row[k] for k in keys if k in row}


def integer(value):
    if not str(value).isdigit() or int(value) < 0:
        raise Upstream
    return int(value)


def page(data):
    if not isinstance(data, dict) or not isinstance(data.get('list'), list):
        raise Upstream
    if not all(isinstance(row, dict) for row in data['list']):
        raise Upstream
    return integer(data.get('total')), data['list']


class Reports:
    """Filter by verified gateway receipts before pagination. Never cache a whole-institution result."""
    def __init__(self, ledger, read):
        self.ledger, self.read = ledger, read
        self.cache = OrderedDict()
        self.lock = threading.Lock()

    def fetch(self, action, query, owners):
        start = time.monotonic()
        result, seen, total, index = [], set(), None, 1
        while True:
            if time.monotonic() - start > 85:
                raise Upstream
            data = self.read(action, dict(query, page_index=index, page_size=100))
            count, rows = page(data)
            if total is None:
                total = count
            if count != total or len(rows) != min(100, total-(index-1)*100):
                raise Upstream
            for row in rows:
                code = row.get('code')
                if not isinstance(code, str) or not code:
                    raise Upstream
                if code not in owners:
                    continue
                if action == 'getorder':
                    external, star = owners[code]
                    if row.get('real_star_user_id') != external:
                        continue
                    if str(row.get('project_type')) not in ('2', '短剧'):
                        continue
                    item = pick(row, ORDER_FIELDS)
                    item['real_star_user_id'] = star
                    # Refund and recharge for a reference can be separate events.
                    key = (row.get('ref_order_id'), row.get('status_text'), row.get('create_time'), code)
                else:
                    if row.get('ad_time') != query['date'] or str(row.get('project_type')) != '2':
                        raise Upstream
                    item = pick(row, AD_FIELDS)
                    key = (row['ad_time'], code)
                if key in seen or not key[0]:
                    raise Upstream
                seen.add(key)
                result.append(item)
            if index*100 >= total:
                return result
            index += 1

    def query(self, action, body):
        attrs = ('date', 'project_type') if action == 'getadlist' else ('begin_time', 'end_time', 'status', 'project_type')
        query = pick(body, attrs)
        if not self.lock.acquire(timeout=2):
            return 429, dict(code=429, message='正在处理其他报表，请稍后查询', data=None)
        try:
            owners = self.ledger.ownership()
            key = (action, tuple(query.items()), len(owners))
            if not owners or ('code' in body and body['code'] not in owners):
                rows = []
            else:
                expires, rows = self.cache.get(key, (0, []))
                if expires <= time.monotonic():
                    rows = self.fetch(action, query, owners)
                    self.cache[key] = (time.monotonic()+60, rows)
                    if len(self.cache) > 12:
                        self.cache.popitem(last=False)
                # Also recheck ownership on cache hits, including collisions found after a refresh.
                rows = [r for r in rows if r['code'] in owners and
                        (action != 'getorder' or r['real_star_user_id'] == owners[r['code']][1])]
            if 'code' in body:
                rows = [r for r in rows if r['code'] == body['code']]
            if 'story_id' in body:
                rows = [r for r in rows if str(r.get('story_id')) == body['story_id']]
            offset = (body['page_index']-1)*body['page_size']
            return success(dict(total=len(rows), list=rows[offset:offset+body['page_size']]))
        finally:
            self.lock.release()


def success(data):
    return 200, dict(code=200, message='Success', data=data)


class Gateway:
    def __init__(self, ledger, provider):
        self.ledger = ledger
        self.provider = provider
        self.reports = Reports(ledger, self.read)

    def post(self, action, payload, rid):
        if action not in ACTIONS:
            raise Invalid('接口不存在')
        r = self.provider._post('/api/story/'+action, payload, rid,
                                read_timeout=120 if action == 'getcodeinfo' else 60 if action == 'addplatformaccount' else 20)
        return r.status_code, r.json()

    def read(self, action, payload):
        try:
            status, reply = self.post(action, payload, uuid.uuid4().hex)
            if status != 200 or not isinstance(reply, dict) or reply.get('code') != 200:
                raise Upstream
            return reply['data']
        except Exception as exc:
            print('upstream_read_error action=%s type=%s' % (action, type(exc).__name__), flush=True)
            raise Upstream from None

    def dispatch(self, action, raw):
        body = parse(action, raw)
        if action in ('getcodeinfo', 'addplatformaccount'):
            return self.ledger.create(action, body, self.post)
        if action in ('getorder', 'getadlist'):
            return self.reports.query(action, body)
        data = self.read(action, body)
        if action in ('getlist', 'recommend'):
            total, rows = page(data)
            fields = RECOMMEND_FIELDS if action == 'recommend' else CATALOG_FIELDS
            return success(dict(total=total, list=[pick(row, fields) for row in rows]))
        if not isinstance(data, list) or any(not isinstance(i, dict) for i in data):
            raise Upstream
        return success([pick(i, ('epis_no','epis_url')) for i in data])


def configured(directory, institution, token, existing):
    settings = SimpleNamespace(institution_user_id=institution, token=token,
                               api_base='https://kocapi-cn.cdreader.com', api_interval=0.4)
    return Gateway(Ledger(directory, institution, existing), ProviderClient(settings))
