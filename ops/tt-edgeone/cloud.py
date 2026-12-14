"""Tencent API calls from the CPU credential store; no credentials in output."""
import datetime
import hashlib
import hmac
import json
import time
import urllib.request
from pathlib import Path

ZONE = 'zone-3y5ttq1iqrnu'
HOST = 'ai.yingliangads.com'
ROOT = Path('/mnt/data-disk/tt-global-cdn/production-20261203')


def call(action, params, service='teo'):
    if 'ZoneId' in params:
        assert params['ZoneId'] == ZONE
    cred = json.loads(Path('/root/.config/tencentcloud-billing/credentials.json').read_text())
    host = service + '.tencentcloudapi.com'
    stamp = int(time.time())
    date = datetime.datetime.fromtimestamp(stamp, datetime.timezone.utc).strftime('%Y-%m-%d')
    payload = json.dumps(params, separators=(',', ':')).encode()
    canonical = ('POST\n/\n\ncontent-type:application/json; charset=utf-8\nhost:' + host
                 + '\n\ncontent-type;host\n' + hashlib.sha256(payload).hexdigest())
    scope = date + '/' + service + '/tc3_request'
    signed = 'TC3-HMAC-SHA256\n' + str(stamp) + '\n' + scope + '\n' + hashlib.sha256(canonical.encode()).hexdigest()
    def mac(key, value):
        return hmac.new(key, value.encode(), hashlib.sha256).digest()
    key = mac(mac(mac(('TC3' + cred['SecretKey']).encode(), date), service), 'tc3_request')
    signature = hmac.new(key, signed.encode(), hashlib.sha256).hexdigest()
    headers = {'Content-Type':'application/json; charset=utf-8', 'Host':host,
               'X-TC-Action':action, 'X-TC-Version':'2021-03-23' if service == 'dnspod' else '2022-09-01',
               'X-TC-Timestamp':str(stamp), 'Authorization':'TC3-HMAC-SHA256 Credential=' + cred['SecretId']
               + '/' + scope + ', SignedHeaders=content-type;host, Signature=' + signature}
    if cred.get('Token'):
        headers['X-TC-Token'] = cred['Token']
    request = urllib.request.Request('https://' + host, data=payload, headers=headers, method='POST')
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=30) as response:
        result = json.load(response)['Response']
    if 'Error' in result:
        raise RuntimeError(json.dumps(result['Error']) + ' request=' + result.get('RequestId', ''))
    return result
