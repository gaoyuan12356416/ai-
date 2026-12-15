#!/usr/bin/env python3
"""Recover FB automatic-post receipts using GETs only; never replay a write."""
from __future__ import annotations

import argparse
from contextlib import closing
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import time

import requests

UTC = timezone.utc
DB = '/mnt/data-disk/fb-auto-post-publisher/fb-auto-post.sqlite3'
FIELDS = ('_social_mobo', 'content_id', 'long_url', 'moboreels_json', 'id', 'run_id', 'page_id', 'material_id', 'status', 'unknown_outcome',
          'short_url', 'message_text', 'graph_post_id', 'started_at_utc',
          'completed_at_utc', 'lease_owner', 'lease_expires_at_utc', 'attempt_count')
SCHEMA = '''
CREATE TABLE IF NOT EXISTS fb_auto_receipt_lookup_state(
 task_id INTEGER PRIMARY KEY,checked_at_utc TEXT NOT NULL,next_check_at_utc TEXT NOT NULL,
 check_count INTEGER NOT NULL,outcome TEXT NOT NULL,
 original_error_code TEXT NOT NULL,original_error_message TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS fb_auto_receipt_lookup_audit(
 id INTEGER PRIMARY KEY AUTOINCREMENT,task_id INTEGER NOT NULL,
 checked_at_utc TEXT NOT NULL,outcome TEXT NOT NULL,evidence_json TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS fb_auto_receipt_lookup_audit_task
 ON fb_auto_receipt_lookup_audit(task_id,id);
'''
MESSAGES = {
    'not_found': '未查到匹配原帖，结果仍未知',
    'ambiguous': '匹配到多个原帖，需人工核对',
    'scan_incomplete': '帖子列表未完整读完，稍后继续核对',
    'credential_unavailable': 'Page暂无有效读取授权，需恢复授权',
    'identity_missing': '原任务缺少唯一短链或提交时间，需人工核对',
    'evidence_mismatch': '原帖身份或发布时间不匹配，需人工核对',
    'processing': '已找到原视频，Meta尚未确认发布完成',
    'processing_failed': '原视频返回处理失败，需人工核对',
    'network_error': 'Meta读取暂时失败',
    'source_unavailable': 'Page授权查询暂时失败',
    'response_invalid': 'Meta读取响应无效',
    'budget_exhausted': '本轮读取时间已到，下一轮继续',
    'receipt_conflict': '原帖已关联其他任务，需人工核对',
    'inspection_error': '本条核对发生异常，已记录并延后重查',
}


def now():
    return datetime.now(UTC)


def iso(value):
    return value.astimezone(UTC).isoformat(timespec='seconds')


def parsed(value):
    # Graph emits +0000; the production Python 3.9 requires +00:00.
    text = re.sub(r'([+-]\d{2})(\d{2})$', r'\1:\2', str(value).replace('Z', '+00:00'))
    result = datetime.fromisoformat(text)
    if result.tzinfo is None:
        raise ValueError('timezone_missing')
    return result.astimezone(UTC)


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def connect(path, readonly=True):
    conn = sqlite3.connect(Path(path).resolve(strict=True).as_uri() +
                           ('?mode=ro' if readonly else '?mode=rw'), uri=True, timeout=10)
    conn.row_factory = sqlite3.Row
    if readonly:
        conn.execute('PRAGMA query_only=ON')
    return conn


def available(task, checked):
    if task['status'] != 'unknown' or not task['unknown_outcome']:
        return False
    lease = task.get('lease_expires_at_utc')
    return not lease or parsed(lease) <= checked



def social_mobo_identity(conn, task):
    """A Mobo /m/ URL is opaque. Confirm its original binding before looking up a Page post."""
    short = task.get("short_url") or ""
    if not re.fullmatch(r"https://ai\.yingliangads\.com/m/[A-Za-z0-9_-]{8,128}", short):
        return False
    try:
        frozen = json.loads(task.get("moboreels_json") or "{}")
        link, material = frozen["link"], frozen["material"]
        story = str(task["content_id"])
        if not (story.isdigit() and str(task["material_id"]).isdigit()
                and "{{m_url}}" in frozen["message_template"]
                and str(material["material_id"]) == str(task["material_id"])
                and str(material["content_id"]) == story == str(material["moboreels_story_id"])
                and str(link["story_id"]) == story and link["status"] == "succeeded"
                and link["short_url"] == short and link["target_url"] == task["long_url"]
                and re.fullmatch(r"https://(?:[A-Za-z0-9-]+\.)*moboreels\.com/[^ \r\n]+", link["target_url"])
                and re.fullmatch(r"[0-9a-f]{64}", link["short_link_id"])
                and link["promotion_request_id"] and link["promotion_key"]):
            return False
        run = conn.execute("SELECT config_json FROM fb_auto_run WHERE id=?", (task["run_id"],)).fetchone()
        if not run or "社媒moboreel" not in json.loads(run[0]).get("material_products", []):
            return False
    except (AttributeError, ValueError, TypeError, KeyError):
        return False
    # The Page and exact public URL must belong to a single task across both posting paths.
    if conn.execute("SELECT 1 FROM fb_auto_task WHERE page_id=? AND short_url=? AND id<>? LIMIT 1",
                    (task["page_id"], short, task["id"])).fetchone():
        return False
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='fb_video_task'").fetchone():
        if conn.execute("SELECT 1 FROM fb_video_task WHERE page_id=? AND short_url=? LIMIT 1",
                        (task["page_id"], short)).fetchone():
            return False
    return True


def snapshot(conn, task):
    result = dict(task)
    result['_social_mobo'] = social_mobo_identity(conn, result)
    result['_attempts'] = [dict(r) for r in conn.execute(
        'SELECT id,sequence,result_kind,error_code,credential_id,created_at_utc '
        'FROM fb_auto_publish_attempt WHERE task_id=? ORDER BY id', (task['id'],))]
    return result


def fingerprint(task):
    return digest({**{key: task.get(key) for key in FIELDS}, '_attempts': task['_attempts']})


def candidates(path, run_ids, limit, checked):
    with closing(connect(path)) as conn:
        conn.execute('BEGIN')
        has_state = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                                 "AND name='fb_auto_receipt_lookup_state'").fetchone()
        join = ' LEFT JOIN fb_auto_receipt_lookup_state s ON s.task_id=t.id' if has_state else ''
        params = []
        scope = ''
        if run_ids:
            scope = ' AND t.run_id IN (' + ','.join('?' for _ in run_ids) + ')'
            params += run_ids
        base = ("SELECT t.* FROM fb_auto_task t" + join +
                " WHERE t.status='unknown' AND t.unknown_outcome=1" + scope +
                " AND (t.lease_expires_at_utc='' OR julianday(t.lease_expires_at_utc)<=julianday(?))")
        params.append(iso(checked))
        if has_state:
            due = conn.execute(base + ' AND s.next_check_at_utc<=? '
                               'ORDER BY s.next_check_at_utc,t.id DESC LIMIT ?',
                               params + [iso(checked), limit]).fetchall()
            fresh = conn.execute(base + ' AND s.task_id IS NULL ORDER BY t.id DESC LIMIT ?',
                                 params + [limit]).fetchall()
            # A historical backlog must not starve retries that are due now.
            reserved = min(len(due), max(1, limit // 2))
            rows = due[:reserved] + fresh[:limit - reserved]
            rows += due[reserved:reserved + limit - len(rows)]
        else:
            rows = conn.execute(base + ' ORDER BY t.id DESC LIMIT ?', params + [limit]).fetchall()
        result = []
        for row in rows:
            task = snapshot(conn, dict(row))
            state = conn.execute('SELECT check_count FROM fb_auto_receipt_lookup_state WHERE task_id=?',
                                 (task['id'],)).fetchone() if has_state else None
            task['_check_count'] = state['check_count'] if state else 0
            result.append(task)
        return result


class ReadError(Exception):
    def __init__(self, code):
        self.code = code


class GraphReader:
    """Only fixed-origin GET requests. Tokens and raw API errors never leave memory."""
    def __init__(self, version='v22.0', session=None, deadline=None):
        if not re.fullmatch(r'v[0-9]{2}\.[0-9]', version):
            raise ValueError('invalid_api_version')
        self.base = 'https://graph.facebook.com/' + version + '/'
        self.session = session or requests.Session()
        self.session.trust_env = False
        self.deadline = deadline or (time.monotonic() + 180)

    def get(self, path, token, params):
        remaining = self.deadline - time.monotonic()
        if remaining < 1:
            raise ReadError('budget_exhausted')
        try:
            with self.session.get(self.base + path,
                    headers={'Authorization': 'Bearer ' + token, 'Accept': 'application/json'},
                    params=params, timeout=(min(5, remaining), min(20, remaining)),
                    allow_redirects=False, stream=True) as response:
                chunks = bytearray()
                for chunk in response.iter_content(65536):
                    chunks.extend(chunk)
                    if len(chunks) > 4 * 1024 * 1024:
                        raise ReadError('response_invalid')
                    if time.monotonic() > self.deadline:
                        raise ReadError('budget_exhausted')
                try:
                    data = json.loads(chunks)
                except (ValueError, UnicodeError):
                    raise ReadError('response_invalid') from None
                if not isinstance(data, dict):
                    raise ReadError('response_invalid')
                if response.status_code != 200 or 'error' in data:
                    error = data.get('error') or {}
                    code = str(error.get('code', '')) if isinstance(error, dict) else ''
                    if code in {'10', '102', '190', '200', '283'} or (
                            code == '100' and str(error.get('error_subcode')) == '33'):
                        raise ReadError('credential_unavailable')
                    raise ReadError('graph_' + code if re.fullmatch(r'[0-9]{1,6}', code) else 'response_invalid')
                return data
        except requests.RequestException:
            raise ReadError('network_error') from None

    @staticmethod
    def exact_link(text, link):
        # Full task-specific path, not a substring of another URL or task ID.
        return bool(re.search(r'(?<![A-Za-z0-9_/?&=.-])' + re.escape(link) +
                              r'(?![A-Za-z0-9_/?&=.#%-])', str(text or '')))

    def inspect(self, task, token):
        link = task.get('short_url') or ''
        if ((link != 'https://gy.g2flow.com/s2l/fb/' + str(task['id']) + '.html' and not task.get('_social_mobo'))
                or not self.exact_link(task.get('message_text'), link)
                or not re.fullmatch(r'[1-9][0-9]{3,40}', str(task['page_id']))):
            return {'outcome': 'identity_missing'}
        try:
            start = parsed(task['started_at_utc']) - timedelta(minutes=15)
            end = max([parsed(task['completed_at_utc'] or task['started_at_utc'])] +
                      [parsed(a['created_at_utc']) for a in task['_attempts']]) + timedelta(days=1)
        except (ValueError, TypeError):
            return {'outcome': 'identity_missing'}
        evidence = {'page_id': task['page_id'], 'short_url_sha256': digest(link),
                    'request_start': iso(start), 'request_end': iso(end), 'platform_methods': ['GET']}
        object_id = task.get('graph_post_id') or ''
        if not object_id:
            params = {'fields': 'id,message,created_time,from,attachments{target,media_type,type}',
                      'limit': 100, 'since': int(start.timestamp()), 'until': int(end.timestamp())}
            matches = {}
            cursors = set()
            complete = False
            for _ in range(5):
                data = self.get(task['page_id'] + '/published_posts', token, params)
                if not isinstance(data.get('data'), list):
                    raise ReadError('response_invalid')
                for post in data['data']:
                    if not isinstance(post, dict):
                        raise ReadError('response_invalid')
                    if not self.exact_link(post.get('message'), link):
                        continue
                    if ((post.get('from') or {}).get('id') != task['page_id'] or
                            not str(post.get('id', '')).startswith(task['page_id'] + '_')):
                        return {'outcome': 'evidence_mismatch', **evidence}
                    try:
                        if not start <= parsed(post.get('created_time')) <= end:
                            return {'outcome': 'evidence_mismatch', **evidence}
                    except (ValueError, TypeError):
                        return {'outcome': 'evidence_mismatch', **evidence}
                    videos = {str(a.get('target', {}).get('id', '')) for a in
                              (post.get('attachments') or {}).get('data', [])
                              if a.get('media_type') == 'video'}
                    if len(videos) != 1:
                        return {'outcome': 'evidence_mismatch', **evidence}
                    matches[str(post['id'])] = next(iter(videos))
                paging = data.get('paging') or {}
                if not paging.get('next'):
                    complete = True
                    break
                cursor = (paging.get('cursors') or {}).get('after')
                if not isinstance(cursor, str) or not cursor or cursor in cursors or len(cursor) > 2048:
                    break
                cursors.add(cursor)
                params['after'] = cursor
            evidence.update(matched_post_ids=sorted(matches), scan_complete=complete)
            if len(matches) > 1:
                return {'outcome': 'ambiguous', **evidence}
            if not complete:
                return {'outcome': 'scan_incomplete', **evidence}
            if not matches:
                return {'outcome': 'not_found', **evidence}
            object_id = next(iter(matches.values()))
        if not re.fullmatch(r'[1-9][0-9]{0,40}', object_id):
            return {'outcome': 'evidence_mismatch', **evidence}
        video = self.get(object_id, token, {'fields': 'id,description,from,status,created_time'})
        if (video.get('id') != object_id or (video.get('from') or {}).get('id') != task['page_id']
                or not self.exact_link(video.get('description'), link)):
            return {'outcome': 'evidence_mismatch', **evidence}
        try:
            created = parsed(video.get('created_time'))
            if not start <= created <= end:
                return {'outcome': 'evidence_mismatch', **evidence}
        except (ValueError, TypeError):
            return {'outcome': 'evidence_mismatch', **evidence}
        status = video.get('status') or {}
        phase = status.get('publishing_phase') or {}
        evidence.update(video_id=object_id, created_at_utc=iso(created), video_status=status,
                        description_sha256=digest(video.get('description')),
                        original_graph_id=task.get('graph_post_id') or '')
        if (status.get('video_status') != 'ready' or phase.get('status') != 'complete'
                or phase.get('publish_status') != 'published'):
            failed = any(p.get('status') in {'error', 'failed'} for p in
                         (status.get('uploading_phase') or {}, status.get('processing_phase') or {}, phase))
            return {'outcome': 'processing_failed' if failed else 'processing', **evidence}
        try:
            published = parsed(phase['publish_time'])
            if published < created or published > now() + timedelta(minutes=5):
                return {'outcome': 'evidence_mismatch', **evidence}
        except (KeyError, ValueError, TypeError):
            return {'outcome': 'evidence_mismatch', **evidence}
        return {'outcome': 'published', 'published_at_utc': iso(published), **evidence}


def lookup(task, pages, graph):
    try:
        credentials = pages.eligible_credentials(task['page_id'])
    except Exception:
        return {'outcome': 'source_unavailable'}
    if not credentials:
        return {'outcome': 'credential_unavailable'}
    preferred = [a['credential_id'] for a in reversed(task['_attempts'])]
    credentials.sort(key=lambda c: preferred.index(c.credential_id) if c.credential_id in preferred else len(preferred))
    # Rotate after a credential-only failure so large credential sets cannot starve.
    offset = task['_check_count'] * 4 % len(credentials)
    credentials = credentials[offset:] + credentials[:offset]
    for credential in credentials[:4]:
        try:
            result = graph.inspect(task, credential.token)
            result['credential_id'] = credential.credential_id
            return result
        except ReadError as exc:
            if exc.code != 'credential_unavailable':
                return {'outcome': exc.code}
    return {'outcome': 'credential_unavailable'}


def record(path, frozen, evidence, checked):
    """Compare original task/attempt identity and atomically record positive proof."""
    with closing(connect(path, False)) as conn:
        conn.execute('BEGIN IMMEDIATE')
        row = conn.execute('SELECT * FROM fb_auto_task WHERE id=?', (frozen['id'],)).fetchone()
        if not row:
            return 'state_changed'
        current = snapshot(conn, dict(row))
        if not available(current, checked) or fingerprint(current) != fingerprint(frozen):
            return 'state_changed'
        evidence = dict(evidence)
        outcome = evidence['outcome']
        if outcome == 'published':
            vid = evidence['video_id']
            conflict = conn.execute('SELECT 1 FROM fb_auto_task WHERE graph_post_id=? AND id<>? LIMIT 1',
                                    (vid, current['id'])).fetchone()
            if conn.execute("SELECT 1 FROM sqlite_master WHERE name='fb_video_task'").fetchone():
                conflict = conflict or conn.execute('SELECT 1 FROM fb_video_task WHERE graph_post_id=? LIMIT 1', (vid,)).fetchone()
            conflict = conflict or conn.execute('SELECT 1 FROM fb_auto_publish_ledger WHERE graph_post_id=? AND task_id<>? LIMIT 1',
                                                (vid, current['id'])).fetchone()
            ledger = conn.execute('SELECT * FROM fb_auto_publish_ledger WHERE task_id=?', (current['id'],)).fetchone()
            if (conflict or not ledger or ledger['status'] != 'unknown'
                    or ledger['page_id'] != current['page_id'] or ledger['material_id'] != current['material_id']
                    or (ledger['graph_post_id'] and ledger['graph_post_id'] != vid)):
                evidence['outcome'] = outcome = 'receipt_conflict'
        state = conn.execute('SELECT * FROM fb_auto_receipt_lookup_state WHERE task_id=?', (current['id'],)).fetchone()
        count = state['check_count'] + 1 if state else 1
        original_code = state['original_error_code'] if state else current['error_code']
        original_message = state['original_error_message'] if state else current['error_message']
        delay = 300 if count <= 3 else 1800 if count <= 6 else 21600
        next_check = '' if outcome == 'published' else iso(checked + timedelta(seconds=delay))
        if outcome == 'published':
            from features.fb_auto_posts.core import FBAutoPostStore
            conn.execute("""UPDATE fb_auto_task SET status='published',graph_post_id=?,unknown_outcome=0,
                error_code='',error_message='',lease_owner='',lease_expires_at_utc='',next_reconcile_at_utc='',
                completed_at_utc=? WHERE id=?""", (evidence['video_id'], evidence['published_at_utc'], current['id']))
            FBAutoPostStore._upsert_ledger(conn, current['id'], current['page_id'], current['material_id'],
                                          'published', evidence['video_id'], 0, False, '', iso(checked))
            FBAutoPostStore._refresh_run(conn, current['run_id'], iso(checked))
        else:
            label = MESSAGES.get(outcome, 'Meta读取失败（' + outcome + '）')
            local = checked.astimezone(timezone(timedelta(hours=8))).strftime('%m-%d %H:%M')
            retry = parsed(next_check).astimezone(timezone(timedelta(hours=8))).strftime('%m-%d %H:%M')
            message = original_message[:180] + '；最近核对 ' + local + '：' + label + '；下次 ' + retry + '，保留防重'
            conn.execute('UPDATE fb_auto_task SET error_message=?,next_reconcile_at_utc=? WHERE id=?',
                         (message[:500], next_check, current['id']))
        conn.execute('INSERT INTO fb_auto_receipt_lookup_state VALUES(?,?,?,?,?,?,?) '
                     'ON CONFLICT(task_id) DO UPDATE SET checked_at_utc=excluded.checked_at_utc,'
                     'next_check_at_utc=excluded.next_check_at_utc,check_count=excluded.check_count,outcome=excluded.outcome',
                     (current['id'], iso(checked), next_check, count, outcome, original_code, original_message))
        conn.execute('INSERT INTO fb_auto_receipt_lookup_audit(task_id,checked_at_utc,outcome,evidence_json) VALUES(?,?,?,?)',
                     (current['id'], iso(checked), outcome, json.dumps(evidence, ensure_ascii=False, sort_keys=True)))
        conn.commit()
        return outcome


def run(args, pages, graph):
    if args.apply:
        with closing(connect(args.db, False)) as conn:
            conn.executescript(SCHEMA)
    results = []
    for task in candidates(args.db, args.run_id, args.max_tasks, now()):
        if time.monotonic() >= graph.deadline:
            break
        try:
            evidence = lookup(task, pages, graph)
            result = record(args.db, task, evidence, now()) if args.apply else evidence['outcome']
            item = {'task_id': task['id'], 'run_id': task['run_id'], 'outcome': result}
            if evidence.get('video_id'):
                item['video_id'] = evidence['video_id']
        except Exception as exc:
            # A local malformed row cannot prevent the rest of the batch.
            item = {'task_id': task['id'], 'outcome': 'inspection_error', 'error_type': type(exc).__name__}
            if args.apply:
                try:
                    record(args.db, task, {'outcome': 'inspection_error',
                                          'error_type': type(exc).__name__}, now())
                except Exception:
                    # A database outage is logged, never replaced by an invented receipt.
                    item['audit_unavailable'] = True
        results.append(item)
        print(json.dumps(item, ensure_ascii=False), flush=True)
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db', default=DB)
    parser.add_argument('--runtime', default='/opt/fb-auto-post/current')
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--run-id', action='append', type=int, default=[])
    parser.add_argument('--max-tasks', type=int, default=20)
    parser.add_argument('--max-seconds', type=int, default=180)
    args = parser.parse_args()
    if not 1 <= args.max_tasks <= 100 or not 10 <= args.max_seconds <= 600:
        parser.error('invalid batch bounds')
    sys.path.insert(0, args.runtime)
    from features.fb_auto_posts.repositories import PagePoolRepository
    from features.fb_video_publish.runtime_source import BrokerReadOnlyMySQL
    pages = PagePoolRepository(BrokerReadOnlyMySQL(os.environ))
    graph = GraphReader(os.environ.get('FB_GRAPH_API_VERSION', 'v22.0'),
                        deadline=time.monotonic() + args.max_seconds)
    # Separate readback lock: no manipulation of native publication leases.
    lock = None
    if args.apply:
        import fcntl
        lock = open(str(Path(args.db).parent / 'receipt-lookup.lock'), 'a')
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print('{"status":"already_running"}')
            return 0
    try:
        result = run(args, pages, graph)
        print(json.dumps({'checked': len(result), 'published': sum(r['outcome'] == 'published' for r in result),
                          'apply': args.apply, 'platform_writes': 0}), flush=True)
    finally:
        graph.session.close()
        if lock:
            lock.close()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
