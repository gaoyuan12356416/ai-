"""Approximate publishing costs, using local receipts and a dated public price list.

This is deliberately not a bill. Unknown components stay unknown; no media or
external APIs are fetched by the report or its read-only snapshot collector.
"""
import hashlib
import json
import os
import threading
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

DEFAULT_PATH = '/mnt/data-disk/social-publish-cost/current.json'
PRICE_DATE = '2026-11-30'
TRAFFIC_USD_GIB = Decimal('0.12')
PRICING = {
    'checked_on': PRICE_DATE,
    'traffic_usd_per_gib': str(TRAFFIC_USD_GIB),
    'traffic_url': 'https://www.tencentcloud.com/document/product/213/39743',
    'x_url': 'https://docs.x.com/x-api/getting-started/pricing',
    'x_usd': {'post_with_url': '0.200', 'post_without_url': '0.015', 'repost': '0.015'},
    'note': '按当前刊例价估算历史发布：接口费＋视频体积÷1024³×$0.12，一次传输；'
            '流量统一参考腾讯云香港公网流出价，不代表实际链路或账单。'
            '缺少体积或接口费时仅计已知部分；未计无法核算的重试、额外传输、存储、算力、会员等费用。',
}
FIELDS = ('cost_microusd', 'api_cost_microusd', 'traffic_cost_microusd',
          'cost_known_count', 'cost_api_known_count', 'cost_traffic_known_count')
METRICS = ('cost_per_publish', 'revenue_per_publish')
_lock = threading.Lock()
_cache = {}


def micros(amount):
    return int((Decimal(amount) * 1000000).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def snapshot(path=None):
    path = Path(path or os.environ.get('SOCIAL_PUBLISH_COST_SNAPSHOT') or DEFAULT_PATH)
    try:
        stat = path.stat()
        key = (str(path), stat.st_ino, stat.st_size, stat.st_mtime_ns)
        with _lock:
            if key not in _cache:
                value = json.loads(path.read_text(encoding='utf-8'))
                if value.get('schema') != 1 or not isinstance(value.get('records'), dict) or not value.get('version'):
                    raise ValueError('invalid_cost_snapshot')
                _cache.clear()
                _cache[key] = value
            return _cache[key]
    except (OSError, ValueError, TypeError):
        return {'schema': 1, 'version': 'unavailable', 'records': {}, 'generated_at': None}


def version():
    return snapshot()['version']


def increments(fact_id, data):
    value = data.get('records', {}).get(fact_id, {})
    api, size = value.get('api_microusd'), value.get('traffic_bytes')
    api_known = type(api) is int and api >= 0
    traffic_known = type(size) is int and size >= 0
    traffic = micros(Decimal(size) / (1024 ** 3) * TRAFFIC_USD_GIB) if traffic_known else 0
    return dict(zip(FIELDS, ((api if api_known else 0) + traffic,
                            api if api_known else 0, traffic, int(api_known or traffic_known),
                            int(api_known), int(traffic_known))))


def display(result):
    count = result.get('published_count')
    result['revenue_per_publish'] = (round(result['revenue_cents'] / 100 / count, 4)
                                    if count and result.get('revenue') is not None else None)
    known = result.get('cost_known_count', 0)
    result['cost_per_publish'] = (round(result.get('cost_microusd', 0) / 1000000 / count, 4)
                                  if count and known else None)
    result['cost_status'] = ('no_publications' if count == 0 else 'unavailable' if not count or not known
                             else 'estimated' if result.get('cost_api_known_count') == count
                             and result.get('cost_traffic_known_count') == count else 'partial')
    result['cost_status_label'] = {'no_publications': '无成功发布', 'unavailable': '无法估算',
                                   'estimated': '估算', 'partial': '估算·有缺项'}[result['cost_status']]
    result['cost_note'] = ('接口费有记录 %s/%s 次，视频流量有记录 %s/%s 次。'
                           '已知接口费 $%.4f，已知流量费 $%.4f；缺项未按零费用确认。' % (
                               result.get('cost_api_known_count', 0), count or 0,
                               result.get('cost_traffic_known_count', 0), count or 0,
                               result.get('api_cost_microusd', 0) / 1000000,
                               result.get('traffic_cost_microusd', 0) / 1000000))
    return result


def content_version(records, errors):
    value = json.dumps([records, errors, PRICING], sort_keys=True, separators=(',', ':')).encode()
    return hashlib.sha256(value).hexdigest()[:24]
