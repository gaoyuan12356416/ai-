#!/usr/bin/env python3
"""Independent, read-only freshness checks and durable private Feishu alerts."""
import argparse
import datetime as dt
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import time
import urllib.parse
import urllib.request
import uuid

from w2a_stats import refresh_lock, BusyError

BEIJING = dt.timezone(dt.timedelta(hours=8))
DEFAULT_CONFIG = '/etc/dramawave-w2a-stats-alerts.json'


def timestamp(value):
    return dt.datetime.fromtimestamp(value, BEIJING).isoformat(timespec='seconds')


def epoch(value):
    return dt.datetime.fromisoformat(value).timestamp() if value else None


def save(path, value):
    temporary = path.with_name(path.name + '.new')
    with temporary.open('w', encoding='utf-8') as stream:
        os.chmod(str(temporary), 0o600)
        json.dump(value, stream, ensure_ascii=False, indent=2)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(str(temporary), str(path))


def unit_state(name):
    result = subprocess.run(['systemctl', 'show', name, '-p', 'LoadState', '-p', 'ActiveState',
                             '-p', 'SubState', '-p', 'Result', '-p', 'ExecMainStatus',
                             '-p', 'ExecMainStartTimestamp', '-p', 'NextElapseUSecRealtime'],
                            capture_output=True, text=True, timeout=10, check=True)
    return dict(line.split('=', 1) for line in result.stdout.splitlines() if '=' in line)


def observe(config):
    result = {'snapshot': {}, 'units': {}, 'read_error': None}
    try:
        source = json.loads(Path(config['api_config']).read_text(encoding='utf-8'))
        path = Path(source['state_dir']) / 'snapshot.sqlite3'
        connection = sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=5)
        connection.row_factory = sqlite3.Row
        try:
            row = connection.execute('SELECT * FROM state WHERE id=1').fetchone()
            result['snapshot'] = {key: row[key] for key in (
                'updated_at', 'stale', 'last_attempt_at', 'last_error', 'scope_valid',
                'history_last_error', 'history_updated_at', 'history_next_day') if row and key in row.keys()}
        finally:
            connection.close()
        for key in ('refresh_service', 'refresh_timer', 'api_service'):
            result['units'][key] = unit_state(config[key])
    except Exception as exc:
        result['read_error'] = type(exc).__name__  # Never log config or driver text.
    return result


def classify(observation, now, config):
    state = observation['snapshot']
    refresh = observation['units'].get('refresh_service', {})
    busy = refresh.get('ActiveState') in ('activating', 'deactivating', 'reloading')
    errors = []
    if observation.get('read_error'):
        errors.append('无法读取接口刷新状态')
    if refresh.get('LoadState') == 'not-found':
        errors.append('刷新任务不存在')
    if refresh.get('ActiveState') == 'failed' or (not busy and refresh.get('Result', 'success') != 'success'):
        errors.append('刷新执行失败（%s）' % refresh.get('Result', 'failed'))
    try:
        age = now - epoch(state.get('updated_at')) if state.get('updated_at') else None
    except (TypeError, ValueError):
        age = None
    if age is None:
        errors.append('尚无可核验的成功快照')
    elif age >= config.get('stale_after_seconds', 5400):
        errors.append('快照已超过 %d 分钟未更新' % (config.get('stale_after_seconds', 5400) // 60))
    if not busy and (state.get('last_error') or state.get('scope_valid') == 0 or state.get('stale')):
        errors.append('近期数据刷新失败或快照不可用')
    api = observation['units'].get('api_service', {})
    if api.get('ActiveState') in ('failed', 'inactive') or api.get('LoadState') == 'not-found':
        errors.append('接口服务未运行')
    if errors:
        return {'level': 'error', 'reasons': errors, 'busy': busy, 'age_seconds': age}
    if state.get('history_last_error'):
        return {'level': 'warning', 'reasons': ['历史回查失败，近期数据已更新并保留'],
                'busy': busy, 'age_seconds': age}
    return {'level': None, 'reasons': [], 'busy': busy, 'age_seconds': age}


def message(config, event_id, kind, finding, observation, now):
    state = observation['snapshot']
    prefix = config.get('message_prefix', '')
    title = 'Opera 接口刷新已恢复' if kind == 'recovery' else ('Opera 接口历史回查警告' if finding['level'] == 'warning' else 'Opera 接口刷新失败告警')
    if kind == 'reminder':
        title += '（持续异常）'
    lines = [prefix + title, '检测时间：' + timestamp(now),
             '最近成功更新：' + (state.get('updated_at') or '暂无'),
             '本轮刷新开始：' + (state.get('last_attempt_at') or '暂无')]
    if kind == 'recovery':
        lines.append('近期数据已恢复正常，历史回查无待处理错误。')
    else:
        lines.extend('原因：' + item for item in finding['reasons'])
    if state.get('history_last_error'):
        lines.append('待回查历史日期：' + str(state.get('history_next_day') or '待核对'))
    timer = observation['units'].get('refresh_timer', {})
    lines.append('小时定时器：' + timer.get('ActiveState', 'unknown'))
    lines.append('接口：/api/v1/dramawave/w2a/2334/daily-stats')
    lines.append('告警编号：OP-' + event_id.replace('-', '')[:16])
    return '\n'.join(lines)


class Feishu:
    """Use the installed feishu-bot skill helper; keep credentials in memory."""
    def __init__(self, config):
        self.config = config
        spec = importlib.util.spec_from_file_location('opera_feishu_helper', config['feishu_helper'])
        self.helper = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.helper)
        credentials = json.loads(Path(config['feishu_config']).read_text(encoding='utf-8'))
        self.helper.APP_ID = credentials['appId']
        self.helper.APP_SECRET = credentials['appSecret']
        self.token = None

    def prepare(self):
        if self.token is None:
            self.token = self.helper.get_tenant_access_token()

    def send(self, event):
        return self.helper.post_json(self.helper.BASE_URL + '/im/v1/messages?receive_id_type=open_id',
            {'receive_id': self.config['receive_id'], 'msg_type': 'text',
             'content': json.dumps({'text': event['text']}, ensure_ascii=False), 'uuid': event['id']}, token=self.token)

    def get(self, path):
        request = urllib.request.Request(self.helper.BASE_URL + path,
                                        headers={'Authorization': 'Bearer ' + self.token})
        with urllib.request.urlopen(request, timeout=20) as response:
            data = json.load(response)
        if data.get('code') != 0:
            raise RuntimeError('Feishu readback rejected')
        return data.get('data', {})

    def find(self, event, now):
        marker = 'OP-' + event['id'].replace('-', '')[:16]
        params = {'container_id_type': 'chat', 'container_id': self.config['chat_id'],
                  'start_time': str(int(event['first_send_at'] - 30)),
                  'end_time': str(int(min(now + 30, event['first_send_at'] + 3600))),
                  'page_size': '50', 'sort_type': 'ByCreateTimeAsc'}
        for _ in range(3):
            data = self.get('/im/v1/messages?' + urllib.parse.urlencode(params))
            for item in data.get('items', []):
                if marker in item.get('body', {}).get('content', '') and not item.get('deleted'):
                    return item.get('message_id')
            if not data.get('has_more'):
                break
            params['page_token'] = data['page_token']
        return None


def deliver(event, sender, persist, now):
    try:
        sender.prepare()
    except Exception as exc:
        event['error_type'] = type(exc).__name__
        persist()
        return False
    uncertain = event['status'] in ('submitting', 'unknown')
    if uncertain:
        try:
            message_id = sender.find(event, now)
        except Exception:
            message_id = None
        if message_id:
            event.update(status='confirmed', message_id=message_id, confirmed_at=now, reconciled=True)
            persist()
            return True
        # Feishu documents UUID deduplication for one hour. Never blindly replay
        # an uncertain send once outside that window; future incidents remain independent.
        if now - event['first_send_at'] >= 3300:
            event['error_type'] = 'UnconfirmedDeliveryNeedsReadback'
            persist()
            return False
    event.setdefault('first_send_at', now)
    event.update(status='submitting', last_send_at=now)
    persist()  # Durable intent before the external write.
    try:
        result = sender.send(event)
    except Exception as exc:
        event.update(status='unknown', error_type=type(exc).__name__)
        persist()
        return False
    message_id = (result.get('data') or {}).get('message_id')
    if result.get('code') == 0 and message_id:
        event.update(status='confirmed', message_id=message_id, confirmed_at=now)
        persist()
        return True
    event.update(status='unknown' if uncertain or result.get('code') == 0 else 'rejected',
                 error_code=result.get('code'))
    persist()
    return False


def check(config, observation=None, now=None, sender=None):
    now = time.time() if now is None else now
    root = Path(config['state_dir'])
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    with refresh_lock(root):
        path = root / 'alerts.json'
        ledger = json.loads(path.read_text(encoding='utf-8')) if path.exists() else {'incident': None, 'events': {}}
        observation = observe(config) if observation is None else observation
        finding = classify(observation, now, config)
        ledger.update(checked_at=timestamp(now), observation=observation, finding=finding)
        incident = ledger['incident']
        key = kind = None
        if finding['level']:
            if incident is None:
                incident = {'id': str(uuid.uuid4()), 'started_at': now}
                ledger['incident'] = incident
            slot = int((now - incident['started_at']) // config.get('remind_after_seconds', 14400))
            key = '%s:%s:%d' % (incident['id'], finding['level'], slot)
            kind = 'alert' if slot == 0 else 'reminder'
        elif incident and not finding['busy']:
            key, kind = incident['id'] + ':recovery', 'recovery'
            ledger['incident'] = None
            for event in ledger['events'].values():
                if event['incident_id'] == incident['id'] and event['status'] in ('queued', 'rejected'):
                    event['status'] = 'superseded'
        if key and key not in ledger['events']:
            event_id = str(uuid.uuid5(uuid.NAMESPACE_URL, 'opera-stats:' + key))
            ledger['events'][key] = {'id': event_id, 'incident_id': incident['id'], 'kind': kind,
                                     'created_at': now, 'status': 'queued',
                                     'text': message(config, event_id, kind, finding, observation, now)}
        persist = lambda: save(path, ledger)
        persist()
        sent = []
        failures = []
        pending = [e for e in ledger['events'].values() if e['status'] not in ('confirmed', 'superseded')]
        current_id = ledger['events'][key]['id'] if key else None
        pending.sort(key=lambda e: (e['id'] != current_id, e.get('last_delivery_check_at', 0), e['created_at']))
        # A new alarm/recovery takes precedence over old uncertain receipts.
        # Rotate bounded readback work so one unavailable receipt cannot starve others.
        for event in pending[:2]:
            event['last_delivery_check_at'] = now
            try:
                if sender is None:
                    sender = Feishu(config)
                ok = deliver(event, sender, persist, now)
            except Exception as exc:
                event['error_type'] = type(exc).__name__
                persist()
                ok = False
            (sent if ok else failures).append(event['id'])
        return {'status': 'delivery_failed' if failures else 'ok', 'level': finding['level'],
                'busy': finding['busy'], 'confirmed': sent, 'delivery_failures': failures}


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument('--config', default=DEFAULT_CONFIG)
    args = parser.parse_args(argv)
    try:
        result = check(json.loads(Path(args.config).read_text(encoding='utf-8')))
    except BusyError:
        result = {'status': 'busy'}
    except Exception as exc:
        result = {'status': 'check_failed', 'error_type': type(exc).__name__}
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result['status'] in ('ok', 'busy') else 1


if __name__ == '__main__':
    raise SystemExit(main())
