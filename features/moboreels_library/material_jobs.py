"""MoboBoost downloads: durable requests and immutable post-submission receipts.

The API is a producer. A single flock-owning worker (possibly multithreaded)
recovers the queue; starting an API server never invalidates worker claims.
"""
from collections import Counter
from contextlib import contextmanager
from functools import wraps
import json
import math
from pathlib import Path
import re
import sqlite3
import time
import uuid

from .material_picker import asset_key
from .material_ratio import RATIOS, asset_ratio, ratio_counts
from .promotions import PromotionError, identity, now

_SCHEMA = """
CREATE TABLE IF NOT EXISTS runs(
    id TEXT PRIMARY KEY, institution TEXT NOT NULL, story_id TEXT NOT NULL,
    lang_id INTEGER NOT NULL, story_name TEXT NOT NULL, actor TEXT NOT NULL,
    status TEXT NOT NULL, error TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL, last_claim REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS versions ON runs(institution,story_id,lang_id);
CREATE UNIQUE INDEX IF NOT EXISTS one_active ON runs(institution,story_id,lang_id)
    WHERE status IN ('queued','listing','running');
CREATE TABLE IF NOT EXISTS items(
    id INTEGER PRIMARY KEY, run_id TEXT NOT NULL REFERENCES runs(id),
    asset_id TEXT NOT NULL, name TEXT NOT NULL, asset TEXT NOT NULL,
    state TEXT NOT NULL, claim TEXT, stage TEXT NOT NULL DEFAULT '',
    received INTEGER NOT NULL DEFAULT 0, total_bytes INTEGER NOT NULL DEFAULT 0,
    error TEXT NOT NULL DEFAULT '', material_id TEXT NOT NULL DEFAULT '',
    receipt_id TEXT NOT NULL DEFAULT '', request TEXT, signature TEXT,
    next_check REAL, pending_owner INTEGER REFERENCES items(id),
    UNIQUE(run_id,asset_id)
);
CREATE INDEX IF NOT EXISTS work ON items(state,next_check);
CREATE INDEX IF NOT EXISTS owner ON items(pending_owner);
CREATE INDEX IF NOT EXISTS signed ON items(signature);
CREATE INDEX IF NOT EXISTS sources ON items(asset_id,state);
CREATE TABLE IF NOT EXISTS asset_url_limits(
    institution TEXT PRIMARY KEY, retry_at REAL NOT NULL
);
"""

# Additive defaults keep the original source snapshots, receipt links and files
# usable for all runs queued before the ratio selector was deployed.
_ADDITIONS = {
    'runs': {'ratio': "TEXT NOT NULL DEFAULT 'all'", 'ratio_counts': "TEXT NOT NULL DEFAULT '{}'",
             'picked': 'INTEGER NOT NULL DEFAULT 0'},
    'items': {'transfer_retries': 'INTEGER NOT NULL DEFAULT 0'},
}


def _safe(text):
    # Worker errors must be display messages, never upstream responses.
    value = re.sub(r'https?://\S+', '[链接]', str(text or ''), flags=re.I)
    return re.sub(r'(?i)(?:bearer |(?:token|cookie|password|secret|sign)\s*[:=])\s*\S+', '[隐藏]', value)[:300]


def _asset(asset, pos):
    # Never retain provider session fields or signed download URLs.
    asset = asset if isinstance(asset, dict) else {}
    key = asset.get('id')
    problem = asset.get('invalid')
    if not isinstance(key, (int, str)) or isinstance(key, bool) or not str(key or '').strip():
        problem = problem or '素材缺少来源 ID'
    if problem:
        return dict(name=_safe(asset.get('name') or f'第 {pos} 条素材'), invalid=_safe(problem))
    return {k: asset[k] for k in ('id', 'name', 'asset_id', 'guid') if k in asset}


def _save_result(method):
    """Retry idempotent local updates only; never repeat the network call."""
    @wraps(method)
    def save(*args, **kwargs):
        for attempt in range(3):
            try:
                return method(*args, **kwargs)
            except sqlite3.OperationalError:
                if attempt == 2:
                    raise
                time.sleep(0.1 * (attempt + 1))
    return save


class MaterialJobs:
    @staticmethod
    def exists(settings):
        return (Path(settings.data_dir) / 'material-import' / 'jobs.sqlite3').is_file()

    def __init__(self, settings):
        self.root = Path(settings.data_dir) / 'material-import'
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.path = self.root / 'jobs.sqlite3'
        self.institution = str(settings.institution_user_id)
        self._initialize()

    @_save_result
    def _initialize(self):
        with self._db() as db:
            db.execute('PRAGMA journal_mode=WAL')
            db.executescript(_SCHEMA)
            # Read schema under the writer lock: worker and API can start together.
            db.execute('BEGIN IMMEDIATE')
            for table, columns in _ADDITIONS.items():
                present = {row['name'] for row in db.execute(f'PRAGMA table_info({table})')}
                for name, declaration in columns.items():
                    if name not in present:
                        db.execute(f'ALTER TABLE {table} ADD COLUMN {name} {declaration}')

    @contextmanager
    def _db(self, write=False):
        db = sqlite3.connect(str(self.path), timeout=5, isolation_level=None)
        try:
            db.row_factory = sqlite3.Row
            db.execute('PRAGMA synchronous=FULL')
            if write:
                db.execute('BEGIN IMMEDIATE')
            yield db
            db.commit()
        finally:
            db.close()

    @staticmethod
    def _run(row):
        return dict(row, actor=json.loads(row['actor']), ratio_counts=json.loads(row['ratio_counts']))

    @staticmethod
    def _project(run, items, details=True):
        timestamp = time.time()
        counts = Counter(x['state'] for x in items)
        result = {k: run[k] for k in ('id', 'story_id', 'lang_id', 'ratio', 'status', 'error', 'updated_at')}
        result['picked'] = bool(run['picked'])
        result['ratio_counts'] = json.loads(run['ratio_counts'])
        result.update(total=len(items), active=[
            {k: x[k] for k in ('name', 'received', 'total_bytes', 'stage')}
            for x in items if x['state'] == 'downloading'
        ])
        # A retry deadline can pass while all download slots are busy. The row
        # then belongs to the normal queue even if its last stage is 'waiting'.
        waiting = [x for x in items if x['state'] == 'queued' and (x['next_check'] or 0) > timestamp]
        result['waiting'] = len(waiting)
        result['queued'] = counts['queued'] - len(waiting)
        result['retry_after'] = 0
        if waiting:
            first = min(waiting, key=lambda x: x['next_check'])
            result['retry_after'] = math.ceil(first['next_check'] - timestamp)
            result['error'] = f"{len(waiting)} 条素材等待重试。{first['error']}"
            result['active'].append({k: first[k] for k in ('name', 'received', 'total_bytes', 'stage', 'error')})
        elif run['status'] == 'queued':
            result['retry_after'] = max(0, math.ceil(run['last_claim'] - timestamp))
            if not result['retry_after']:
                result['error'] = ''
        for state in ('ready', 'skipped', 'failed', 'checking'):
            result[state] = counts[state]
        if details:
            # Old all-ratio jobs already contain the complete source list. Do
            # not infer a full distribution from a filtered subset.
            if not result['ratio_counts'] and run['ratio'] == 'all' and items:
                result['ratio_counts'] = ratio_counts(items)
            result['items'] = []
            for x in items:
                entry = {k: x[k] for k in ('name', 'state', 'error', 'material_id')}
                entry['key'] = asset_key(run['story_id'], run['lang_id'], json.loads(x['asset']))
                if x['state'] == 'queued' and (x['next_check'] or 0) <= timestamp:
                    entry['error'] = ''
                result['items'].append(entry)
        return result

    def _detail(self, db, run):
        if not run:
            return None
        items = db.execute('SELECT * FROM items WHERE run_id=? ORDER BY id', (run['id'],)).fetchall()
        return self._project(run, items)

    def summaries(self, dramas):
        if not dramas:
            return {}
        # Read all displayed versions in one snapshot, outside the catalog cache.
        with self._db() as db:
            db.execute('BEGIN')
            stories = [str(r['story_id']) for r in dramas]
            keys = ','.join('?' for _ in stories)
            rows = db.execute(f"""SELECT * FROM runs WHERE rowid IN (
                SELECT MAX(rowid) FROM runs WHERE institution=? AND story_id IN ({keys})
                GROUP BY story_id,lang_id)""", [self.institution, *stories]).fetchall()
            if not rows:
                return {}
            groups = {r['id']: [] for r in rows}
            keys = ','.join('?' for _ in groups)
            for item in db.execute(f"""SELECT run_id,state,name,received,total_bytes,stage,error,next_check
                                     FROM items WHERE run_id IN ({keys})""", list(groups)):
                groups[item['run_id']].append(item)
            return {(r['story_id'], r['lang_id']): self._project(r, groups[r['id']], False) for r in rows}

    def latest(self, story_id, lang_id=None):
        with self._db() as db:
            db.execute('BEGIN')
            run = db.execute("""SELECT * FROM runs WHERE institution=? AND story_id=?
                             AND (? IS NULL OR lang_id=?) ORDER BY rowid DESC LIMIT 1""",
                             (self.institution, str(story_id), lang_id, lang_id)).fetchone()
            return self._detail(db, run)

    def start(self, drama, actor, ratio='all'):
        _, tenant, user, name = identity(self.institution, actor)
        if not isinstance(ratio, str) or ratio not in RATIOS:
            raise PromotionError('请选全部、9:16、4:5 或其他画幅', 'invalid_ratio', 400)
        story, lang = str(drama['story_id']), int(drama.get('lang_id') or 0)
        if lang <= 0:
            raise PromotionError('当前剧目缺少语种，无法匹配投放素材', 'language_missing', 409)
        with self._db(True) as db:
            run = db.execute("""SELECT * FROM runs WHERE institution=? AND story_id=? AND lang_id=?
                              AND status IN ('queued','listing','running')""",
                             (self.institution, story, lang)).fetchone()
            if run:
                if run['ratio'] != ratio:
                    label = {'all': '全部画幅', 'other': '其他画幅'}.get(run['ratio'], run['ratio'])
                    raise PromotionError(f'当前剧目正在下载「{label}」素材，请在任务完成后切换画幅',
                                         'ratio_conflict', 409)
                return {'run': self._detail(db, run), 'reused': True}
            run_id = uuid.uuid4().hex
            owner = json.dumps(dict(tenant_key=tenant, user_id=user, name=name))
            db.execute("""INSERT INTO runs(id,institution,story_id,lang_id,story_name,actor,status,updated_at,ratio)
                          VALUES (?,?,?,?,?,?,'queued',?,?)""",
                       (run_id, self.institution, story, lang, drama.get('story_name') or story, owner, now(), ratio))
            return {'run': self._detail(db, db.execute('SELECT * FROM runs WHERE id=?', (run_id,)).fetchone()),
                    'reused': False}

    def recover(self):
        """Called once, only after the worker has exclusive ownership."""
        with self._db(True) as db:
            db.execute("""UPDATE runs SET status='queued',updated_at=?
                          WHERE institution=? AND status='listing'""", (now(), self.institution))
            db.execute("""UPDATE items SET state='queued',claim=NULL,stage='resuming'
                          WHERE state='downloading' AND run_id IN (SELECT id FROM runs WHERE institution=?)""",
                       (self.institution,))
            # A crash anywhere across POST is a read-only reconciliation, even
            # if the caller never received the remote receipt number.
            db.execute("""UPDATE items SET next_check=0,claim=NULL,
                          stage=CASE WHEN stage='duplicate' THEN stage ELSE 'checking' END WHERE state='checking'
                          AND pending_owner IS NULL AND claim IS NOT NULL
                          AND run_id IN (SELECT id FROM runs WHERE institution=?)""", (self.institution,))
            for run in db.execute("SELECT id FROM runs WHERE status='running' AND institution=?",
                                  (self.institution,)).fetchall():
                self._refresh(db, run['id'])

    def claim_run(self):
        with self._db(True) as db:
            row = db.execute("""SELECT * FROM runs WHERE institution=? AND status='queued'
                              AND last_claim<=? ORDER BY rowid LIMIT 1""", (self.institution, time.time())).fetchone()
            if not row:
                return None
            db.execute("UPDATE runs SET status='listing',last_claim=0,error='',updated_at=? WHERE id=?",
                       (now(), row['id']))
            return dict(self._run(row), status='listing', last_claim=0, error='')

    @_save_result
    def defer_run(self, run_id, error, delay=60):
        # While the list is pending there are no file claims, so last_claim
        # can hold the next permitted attempt without blocking other titles.
        with self._db(True) as db:
            db.execute("""UPDATE runs SET status='queued',error=?,last_claim=?,updated_at=?
                          WHERE id=? AND institution=? AND status='listing'""",
                       (_safe(error), time.time() + delay, now(), run_id, self.institution))

    @_save_result
    def fail_run(self, run_id, error, status='failed'):
        if status not in ('failed', 'unavailable', 'empty'):
            raise ValueError('素材清单状态无效')
        with self._db(True) as db:
            db.execute("""UPDATE runs SET status=?,error=?,updated_at=?
                          WHERE id=? AND institution=? AND status='listing'""",
                       (status, _safe(error), now(), run_id, self.institution))

    @staticmethod
    def _refresh(db, run_id):
        # Hold the active slot during a real POST. Once only receipt checks are
        # left, allow a new listing without resubmitting unresolved items.
        counts = Counter(x[0] for x in db.execute("""SELECT
                    CASE WHEN state='checking' AND stage='submitting' THEN 'submitting' ELSE state END
                    FROM items WHERE run_id=?""", (run_id,)))
        if not counts:
            status = 'empty'
        elif counts['queued'] or counts['downloading'] or counts['submitting']:
            status = 'running'
        elif counts['checking']:
            status = 'checking'
        elif counts['failed']:
            status = 'partial' if counts['ready'] or counts['skipped'] else 'failed'
        else:
            status = 'completed'
        db.execute('UPDATE runs SET status=?,updated_at=? WHERE id=?', (status, now(), run_id))

    @staticmethod
    def _follow(db, item_id, owner):
        # The original actor and request keep ownership. Duplicates observe its
        # resolution, never send a second POST and never claim the original ID.
        if owner['state'] == 'checking':
            db.execute("""UPDATE items SET state='checking',claim=NULL,pending_owner=?,
                          error='正在核对已有入库回执' WHERE id=?""", (owner['id'], item_id))
        else:
            db.execute("""UPDATE items SET state='skipped',claim=NULL,material_id=?,receipt_id=?
                          WHERE id=?""", (owner['material_id'], owner['receipt_id'], item_id))

    def set_assets(self, run_id, assets, ratio_counts=None):
        rows, seen = [], {}
        for pos, source in enumerate(assets, 1):
            asset = _asset(source, pos)
            if not asset.get('invalid'):
                key = str(asset['id'])
                earlier = seen.get(key)
                if earlier == asset:
                    continue
                if earlier is not None:
                    earlier['invalid'] = asset['invalid'] = '同一素材 ID 对应不同记录，已跳过冲突项'
                seen[key] = asset
            rows.append(asset)
        with self._db(True) as db:
            run = db.execute("""SELECT * FROM runs WHERE id=? AND institution=? AND status='listing'""",
                             (run_id, self.institution)).fetchone()
            if not run:
                raise ValueError('素材任务未处于读取清单阶段')
            self._add_assets(db, run, rows, ratio_counts)

    def _add_assets(self, db, run, rows, ratio_counts):
        run_id = run['id']
        if ratio_counts is not None:
            counts = {k: v for k, v in ratio_counts.items() if k in RATIOS and type(v) is int and v >= 0}
            db.execute('UPDATE runs SET ratio_counts=? WHERE id=?', (json.dumps(counts), run_id))
        for asset in rows:
            if asset.get('invalid'):
                db.execute("""INSERT INTO items(run_id,asset_id,name,asset,state,error)
                           VALUES (?,?,?,'{}','failed',?)""",
                           (run_id, 'invalid-' + uuid.uuid4().hex, _safe(asset.get('name') or asset.get('id')),
                            asset['invalid']))
                continue
            key = str(asset['id'])
            snapshot = json.dumps(asset, sort_keys=True, ensure_ascii=False)
            item_id = db.execute("""INSERT INTO items(run_id,asset_id,name,asset,state)
                                    VALUES (?,?,?,?,'queued')""",
                                 (run_id, key, _safe(asset.get('name') or key), snapshot)).lastrowid
            owner = db.execute("""SELECT i.* FROM items i JOIN runs r ON i.run_id=r.id
                WHERE r.institution=? AND r.story_id=? AND r.lang_id=? AND i.asset_id=?
                  AND i.state IN ('ready','skipped','checking') AND i.asset=?
                ORDER BY i.id DESC LIMIT 1""",
                (self.institution, run['story_id'], run['lang_id'], key, snapshot)).fetchone()
            if owner and (owner['state'] == 'checking' or asset.get('guid') or asset.get('asset_id')):
                if owner['pending_owner']:
                    owner = db.execute('SELECT * FROM items WHERE id=?', (owner['pending_owner'],)).fetchone()
                self._follow(db, item_id, owner)
        self._wait_for_urls(db, run_id)
        self._refresh(db, run_id)

    def _url_retry_at(self, db):
        row = db.execute("SELECT retry_at FROM asset_url_limits WHERE institution=? AND retry_at>?",
                         (self.institution, time.time())).fetchone()
        return row[0] if row else 0

    def url_retry_at(self):
        with self._db() as db:
            return self._url_retry_at(db)

    def _wait_for_urls(self, db, run_id=None):
        until = self._url_retry_at(db)
        if not until:
            return 0
        # Only unused slots which require a new URL. Never displace a later
        # retry, touch a partial transfer, or delay an outstanding receipt.
        return db.execute("""UPDATE items SET next_check=?,stage='waiting',error=?
            WHERE state='queued' AND claim IS NULL AND received=0 AND COALESCE(next_check,0)<?
              AND run_id IN (SELECT id FROM runs WHERE institution=? AND (? IS NULL OR id=?))""",
            (until, 'MoboBoost 暂时限制获取视频地址', until, self.institution, run_id, run_id)).rowcount

    def hold_new_urls(self, until):
        """Honor an explicit getasseturl Retry-After across API and worker restarts."""
        with self._db(True) as db:
            db.execute("""INSERT INTO asset_url_limits(institution,retry_at) VALUES(?,?)
                          ON CONFLICT(institution) DO UPDATE SET retry_at=MAX(retry_at,excluded.retry_at)""",
                       (self.institution, until))
            return self._wait_for_urls(db)

    def confirmed_request(self, drama, asset):
        # Reuse only a previous, confirmed copy of exactly this source version.
        snapshot = json.dumps(_asset(asset, 1), sort_keys=True, ensure_ascii=False)
        with self._db() as db:
            row = db.execute("""SELECT i.request,i.signature FROM items i JOIN runs r ON r.id=i.run_id
                WHERE r.institution=? AND r.story_id=? AND r.lang_id=? AND i.asset_id=? AND i.asset=?
                  AND i.state IN ('ready','skipped') AND i.request IS NOT NULL
                  AND i.receipt_id<>'' AND i.material_id<>'' ORDER BY i.id DESC LIMIT 1""",
                (self.institution, str(drama['story_id']), int(drama['lang_id']), str(asset['id']), snapshot)).fetchone()
        if row:
            req = json.loads(row['request'])
            if req.get('content_sign') == row['signature']:
                return req
        return None

    def choice_states(self, drama, actor):
        """Return only the state for this source version, never another clicker's identity."""
        story, lang = str(drama['story_id']), int(drama['lang_id'])
        with self._db() as db:
            db.execute('BEGIN')
            active = db.execute("""SELECT * FROM runs WHERE institution=? AND story_id=? AND lang_id=?
                                   AND status IN ('queued','listing','running')""",
                                (self.institution, story, lang)).fetchone()
            states = {}
            for row in db.execute("""SELECT i.asset,i.state,i.material_id,i.run_id FROM items i
                    JOIN runs r ON r.id=i.run_id WHERE r.institution=? AND r.story_id=? AND r.lang_id=?
                    ORDER BY i.id DESC""", (self.institution, story, lang)):
                key = asset_key(story, lang, json.loads(row['asset']))
                if key not in states:
                    states[key] = dict(state=row['state'], material_id=row['material_id'],
                                       in_progress=bool(active and active['id'] == row['run_id']))
            return states, not active or self._can_extend(active, actor)

    @staticmethod
    def _can_extend(run, actor):
        original = json.loads(run['actor'])
        return (run['picked'] and run['status'] == 'running' and
                all(original.get(k) == actor.get(k) for k in ('tenant_key', 'user_id')))

    def start_picked(self, drama, actor, assets, counts):
        """Freeze exact provider records atomically. No intermediate 'queued' full-list run."""
        _, tenant, user, name = identity(self.institution, actor)
        story, lang = str(drama['story_id']), int(drama['lang_id'])
        selected = [_asset(asset, i) for i, asset in enumerate(assets, 1)]
        if (not selected or any(a.get('invalid') for a in selected) or
                len({str(a['id']) for a in selected}) != len(selected)):
            raise PromotionError('请重新选择素材', 'selection_invalid', 400)
        ratios = {asset_ratio(a.get('name')) for a in selected}
        ratio = next(iter(ratios)) if len(ratios) == 1 else 'all'
        with self._db(True) as db:
            run = db.execute("""SELECT * FROM runs WHERE institution=? AND story_id=? AND lang_id=?
                                AND status IN ('queued','listing','running')""",
                             (self.institution, story, lang)).fetchone()
            if run:
                if not self._can_extend(run, actor):
                    raise PromotionError('该剧已有下载任务，请查看进度，完成后再提交', 'selection_busy', 409)
                existing = {r['asset_id']: json.loads(r['asset']) for r in db.execute(
                    'SELECT asset_id,asset FROM items WHERE run_id=?', (run['id'],))}
                if any(str(a['id']) in existing and existing[str(a['id'])] != a for a in selected):
                    raise PromotionError('素材版本已变化，请等待当前任务结束后重新选择', 'selection_changed', 409)
                selected = [a for a in selected if str(a['id']) not in existing]
                if not selected:
                    return {'run': self._detail(db, run), 'reused': True, 'added': 0}
                if ratio != run['ratio']:
                    db.execute("UPDATE runs SET ratio='all' WHERE id=?", (run['id'],))
                run_id = run['id']
            else:
                run_id = uuid.uuid4().hex
                owner = json.dumps(dict(tenant_key=tenant, user_id=user, name=name))
                db.execute("""INSERT INTO runs(id,institution,story_id,lang_id,story_name,actor,status,
                                              updated_at,ratio,picked) VALUES (?,?,?,?,?,?,'running',?,?,1)""",
                           (run_id, self.institution, story, lang, drama.get('story_name') or story,
                            owner, now(), ratio))
                run = db.execute('SELECT * FROM runs WHERE id=?', (run_id,)).fetchone()
            self._add_assets(db, run, selected, counts)
            updated = db.execute('SELECT * FROM runs WHERE id=?', (run_id,)).fetchone()
            return {'run': self._detail(db, updated), 'reused': False, 'added': len(selected)}

    def has_pending(self):
        with self._db() as db:
            return bool(db.execute("""SELECT 1 FROM runs WHERE institution=?
                       AND status IN ('queued','listing','running','checking') LIMIT 1""",
                       (self.institution,)).fetchone())

    def claim_item(self, only_checking=False):
        with self._db(True) as db:
            # Preserve partial transfers after restart, then rotate among titles.
            row = db.execute("""SELECT i.* FROM items i JOIN runs r ON r.id=i.run_id
                WHERE r.institution=? AND i.state IN (?,'checking') AND i.claim IS NULL
                    AND i.pending_owner IS NULL AND COALESCE(i.next_check,0)<=?
                ORDER BY (i.state='queued' AND i.received>0) DESC, (i.stage='resuming') DESC,
                         r.last_claim,i.state,i.id LIMIT 1""",
                (self.institution, 'checking' if only_checking else 'queued', time.time())).fetchone()
            if not row:
                return None
            state = 'downloading' if row['state'] == 'queued' else 'checking'
            error = '' if state == 'downloading' else row['error']
            claim = uuid.uuid4().hex
            stage = 'duplicate' if row['stage'] == 'duplicate' else state
            db.execute('UPDATE items SET state=?,claim=?,stage=?,next_check=NULL,error=? WHERE id=?',
                       (state, claim, stage, error, row['id']))
            db.execute('UPDATE runs SET last_claim=?,updated_at=? WHERE id=?',
                       (time.time(), now(), row['run_id']))
            run = db.execute('SELECT * FROM runs WHERE id=?', (row['run_id'],)).fetchone()
            return dict(row, state=state, claim=claim, stage=stage, error=error, run=self._run(run),
                        asset=json.loads(row['asset']), request=json.loads(row['request'] or '{}'))

    @_save_result
    def defer(self, item, error, delay=60, *, transfer_retry=False):
        """Back off one pre-submission download; never requeue a possible POST."""
        with self._db(True) as db:
            updated = db.execute("""UPDATE items SET state='queued',stage='waiting',claim=NULL,next_check=?,error=?,
                                    transfer_retries=transfer_retries+?
                                    WHERE id=? AND claim=? AND state='downloading'""",
                                 (time.time() + delay, _safe(error), int(bool(transfer_retry)), item['id'], item['claim']))
            if updated.rowcount:
                self._refresh(db, item['run_id'])

    def progress(self, item, received, total_bytes, stage='downloading'):
        with self._db(True) as db:
            updated = db.execute("""UPDATE items SET received=?,total_bytes=?,stage=?
                         WHERE id=? AND claim=? AND state='downloading'""",
                         (int(received or 0), int(total_bytes or 0), _safe(stage), item['id'], item['claim']))
            if updated.rowcount:
                db.execute('UPDATE runs SET updated_at=? WHERE id=?', (now(), item['run_id']))

    def mark_submitting(self, item, request):
        """Only True permits a single remote write. Persist the full intent first."""
        signature = request['content_sign']
        if not signature:
            raise ValueError('素材签名为空')
        with self._db(True) as db:
            current = db.execute("""SELECT id FROM items WHERE id=? AND claim=? AND state='downloading'""",
                                 (item['id'], item['claim'])).fetchone()
            if not current:
                return False
            owner = db.execute("""SELECT i.*,r.institution,r.story_id,r.lang_id FROM items i JOIN runs r
                                  ON r.id=i.run_id WHERE i.signature=? AND i.state IN ('ready','skipped','checking')
                                  ORDER BY i.id DESC LIMIT 1""", (signature,)).fetchone()
            if owner:
                if all(owner[k] == item['run'][k] for k in ('institution', 'story_id', 'lang_id')):
                    self._follow(db, item['id'], owner)
                else:
                    db.execute("""UPDATE items SET state='failed',claim=NULL,error='签名对应其他剧目版本'
                                  WHERE id=?""", (item['id'],))
                self._refresh(db, item['run_id'])
                return False
            db.execute("""UPDATE items SET request=?,signature=?,state='checking',stage='submitting'
                          WHERE id=?""", (json.dumps(request, ensure_ascii=False), signature, item['id']))
            self._refresh(db, item['run_id'])
        item.update(request=request, state='checking', stage='submitting')
        return True

    @_save_result
    def checking(self, item, receipt_id='', error='', delay=60, *, duplicate=False):
        if duplicate:
            item['stage'] = 'duplicate'
        stage = 'duplicate' if item['stage'] == 'duplicate' else 'checking'
        if receipt_id and item.get('receipt_id') and str(receipt_id) != item['receipt_id']:
            error = '返回的回执编号不一致，仍在核对原回执'
        elif receipt_id:
            item['receipt_id'] = str(receipt_id)
        with self._db(True) as db:
            updated = db.execute("""UPDATE items SET next_check=?,error=?,claim=NULL,stage=?,
                               receipt_id=COALESCE(NULLIF(receipt_id,''),?)
                               WHERE id=? AND claim=? AND state='checking'""",
                                 (time.time() + delay, _safe(error), stage, item['receipt_id'], item['id'], item['claim']))
            if updated.rowcount:
                self._refresh(db, item['run_id'])

    @_save_result
    def _finish(self, item, state, error='', material_id='', receipt_id=''):
        with self._db(True) as db:
            updated = db.execute("""UPDATE items SET state=?,error=?,material_id=?,claim=NULL,next_check=NULL,
                              receipt_id=COALESCE(NULLIF(receipt_id,''),?)
                              WHERE id=? AND claim=? AND state IN ('downloading','checking')""",
                              (state, _safe(error), str(material_id), str(receipt_id or ''), item['id'], item['claim']))
            if not updated.rowcount:
                return
            others = db.execute('SELECT DISTINCT run_id FROM items WHERE pending_owner=?', (item['id'],)).fetchall()
            if others:
                db.execute("""UPDATE items SET pending_owner=NULL,state=?,material_id=?,error=?,
                              receipt_id=(SELECT receipt_id FROM items WHERE id=?) WHERE pending_owner=?""",
                           ('failed' if state == 'failed' else 'skipped', str(material_id), _safe(error),
                            item['id'], item['id']))
            for run_id in {item['run_id'], *(x['run_id'] for x in others)}:
                self._refresh(db, run_id)

    def ready(self, item, material_id, receipt_id='', skipped=False):
        if not material_id:
            raise ValueError('缺少正式素材 ID')
        if receipt_id and item.get('receipt_id') and str(receipt_id) != item['receipt_id']:
            return self.checking(item, receipt_id)
        self._finish(item, 'skipped' if skipped else 'ready', material_id=material_id, receipt_id=receipt_id)

    def failed(self, item, error):
        """Only for pre-POST failures or a confirmed rejection, never ambiguous writes."""
        if item['stage'] == 'checking' or item.get('receipt_id'):
            return self.checking(item, error=error)
        self._finish(item, 'failed', error=error)
