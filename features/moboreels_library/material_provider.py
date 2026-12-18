"""Read the MoboBoost web catalog as the configured company account."""
import json
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

import requests


class ProviderError(RuntimeError):
    """Messages must be safe for the operator."""


class Unavailable(ProviderError):
    pass


class LoginNeeded(ProviderError):
    pass


class RateLimited(ProviderError):
    pass


class MoboBoost:
    BASE = 'https://kocserver-cn.cdreader.com'
    PREFIX = '/api/v1/res/'

    def __init__(self, credentials='/etc/mobo-asset-import.json', session=None):
        self.credentials = Path(credentials)
        self.session = session or requests.Session()
        self.session.trust_env = False
        self.session.headers.update({'Referer': 'https://ckoc.cdreader.com/',
                                     'Origin': 'https://ckoc.cdreader.com',
                                     'areainterface': 'cn', 'browserlang': 'cn'})
        self.lock = threading.RLock()
        self.next_call = 0.
        self.resume_at = 0.
        self.login_retry = 0.
        self.context = {}

    def _send(self, path, payload):
        # Only call the known login, metadata and download-URL operations.
        delay = self.next_call - time.monotonic()
        if delay > 0:
            time.sleep(delay)
        self.next_call = time.monotonic() + 0.35
        response = self.session.post(self.BASE + path, json=payload, timeout=(8, 25),
                                     allow_redirects=False)
        if response.status_code in (401, 403):
            return {'code': response.status_code}
        if response.status_code == 429:
            return {'code': 429}
        if response.status_code in (500, 502, 503, 504):
            raise requests.RequestException('MoboBoost 暂不可用')
        if response.status_code != 200:
            raise ProviderError('MoboBoost 请求未成功，请稍后重试')
        body = response.json()
        if not isinstance(body, dict):
            raise ProviderError('MoboBoost 返回内容格式异常')
        return body

    def _login(self):
        self.session.headers.pop('Authorization', None)
        try:
            cfg = json.loads(self.credentials.read_text(encoding='utf-8'))
            if not cfg.get('email') or not cfg.get('password'):
                raise ValueError()
        except (OSError, ValueError, AttributeError):
            raise LoginNeeded('请检查服务端 MoboBoost 公司账号配置') from None
        try:
            reply = self._send('/Home/PersonLogin', {'account': cfg['email'], 'pwd': cfg['password']})
        except (requests.RequestException, ProviderError, ValueError):
            raise LoginNeeded('MoboBoost 登录暂时不可用，请稍后重试') from None
        if str(reply.get('code')) == '429' or str(reply.get('statusCode')) == '429':
            self.resume_at = time.monotonic() + 90
            raise RateLimited('MoboBoost 登录请求过于频繁，稍后自动继续')
        token = reply.get('accessToken')
        if (str(reply.get('statusCode')) != '1' or not isinstance(token, str) or not token.strip()
                or str(reply.get('account', '')).casefold() != cfg['email'].casefold()):
            raise LoginNeeded('公司账号登录未通过，请检查账号或完成 MoboBoost 验证')
        self.session.headers['Authorization'] = 'Bearer ' + token

    def _request(self, operation, payload):
        with self.lock:
            if time.monotonic() < self.resume_at:
                raise RateLimited('MoboBoost 限制了下载速度，稍后自动继续')
            if time.monotonic() < self.login_retry:
                raise LoginNeeded('公司账号暂时无法登录，请检查 MoboBoost 验证，稍后自动继续')
            renewed = False
            for attempt in range(3):
                if not self.session.headers.get('Authorization'):
                    try:
                        self._login()
                    except LoginNeeded:
                        self.login_retry = time.monotonic() + 300
                        raise
                try:
                    reply = self._send(self.PREFIX + operation, payload)
                except (requests.RequestException, ValueError):
                    if attempt == 2:
                        break
                    time.sleep(1 + attempt)
                    continue
                code = str(reply.get('code'))
                if code == '429':
                    self.resume_at = time.monotonic() + 90
                    raise RateLimited('MoboBoost 限制了下载速度，稍后自动继续')
                if code in ('401', '403') and not renewed:
                    self.session.headers.pop('Authorization', None)
                    renewed = True
                    continue
                if code in ('401', '403'):
                    self.login_retry = time.monotonic() + 300
                    self.session.headers.pop('Authorization', None)
                    raise LoginNeeded('MoboBoost 登录已失效或无素材访问权限，请核对公司账号')
                if code != '200' or not isinstance(reply.get('data'), dict):
                    raise ProviderError('MoboBoost 未返回有效的素材信息，请稍后重试')
                return reply['data']
        raise ProviderError('MoboBoost 响应超时或异常，请稍后重试')

    def _find(self, run):
        story = str(run['story_id'])
        if not (story.isascii() and story.isdigit() and len(story) <= 19):
            raise Unavailable('剧目 ID 无法用于 MoboBoost 查询')
        page, seen, total = 1, 0, None
        matches = []
        while total is None or seen < total:
            batch = self._request('getlistpc', dict(
                name=story, localType=0, localSubTypeFilter=0, audioType=0,
                orderType=1, pageIndex=page, projectType=2, pageSize=10, ver=2))
            rows = batch.get('list')
            count = batch.get('totalCount')
            if not isinstance(rows, list) or not str(count).isdigit():
                raise ProviderError('剧目检索结果不完整')
            if total is None:
                total = int(count)
            if int(count) != total or (not rows and seen < total) or seen + len(rows) > total:
                raise ProviderError('剧目检索分页发生变化，请刷新重试')
            for row in rows:
                if (isinstance(row, dict) and row.get('agencyName') == 'MoboReels'
                        and str(row.get('projectType')) == '2'
                        and str(row.get('seriesId')) == story
                        and str(row.get('language')) == str(run['lang_id'])):
                    matches.append(row)
            page += 1
            seen += len(rows)
        if len(matches) != 1:
            raise Unavailable('不能唯一匹配 MoboReels 的剧目及语种，请核对剧库')
        row = matches[0]
        if row.get('hasAssetInfo') is False:
            raise Unavailable('MoboBoost 当前未开放该剧目的素材下载')
        if row.get('agencyId') is None or not row.get('core'):
            raise ProviderError('MoboBoost 剧目信息不完整')
        return dict(agencyId=row['agencyId'], seriesId=int(story), projectType=2,
                    language=int(run['lang_id']), core=row['core'])

    def list_assets(self, run):
        context = self._find(run)
        info = self._request('getvideoinfo', context)
        rows = info.get('assetList')
        if not isinstance(rows, list):
            raise ProviderError('MoboBoost 未返回投放素材清单')
        if info.get('hasMore') or int(info.get('assetTotalCount') or 0) > len(rows):
            raise ProviderError('MoboBoost 仍有未读取的投放素材，不能确认完整清单')
        assets = []
        for pos, row in enumerate(rows, 1):
            if not isinstance(row, dict) or not str(row.get('id') or '').strip():
                assets.append(dict(id='invalid-%d' % pos, name='第 %d 条素材' % pos,
                                   invalid='上游素材缺少 ID'))
                continue
            assets.append(dict(id=str(row['id']), name=str(row.get('assetName') or row['id']),
                               asset_id=str(row.get('assetId') or ''), guid=str(row.get('assetGuid') or '')))
        with self.lock:
            # Only metadata required to request a fresh signed URL. Never cache the URL.
            self.context[run['id']] = context
            if len(self.context) > 128:
                self.context.pop(next(iter(self.context)))
        return assets

    def resolve(self, item):
        run, asset = item['run'], item['asset']
        with self.lock:
            context = self.context.get(run['id'])
            if context is None:
                if asset not in self.list_assets(run):
                    raise Unavailable('上游已变更该素材，请重新读取清单')
                context = self.context[run['id']]
            data = self._request('getasseturl', dict(context, id=asset['id']))
        if str(data.get('id')) != str(asset['id']):
            raise ProviderError('上游下载地址与当前素材不匹配')
        url = data.get('assetUrl') or ''
        parts = urlsplit(url)
        if parts.scheme != 'https' or parts.netloc != 'asset-video.cdreader.com':
            raise Unavailable('上游未提供有效的素材下载地址')
        return url
