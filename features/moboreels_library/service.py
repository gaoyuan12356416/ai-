import argparse
import fcntl
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import os
import re
import secrets
import sqlite3
import subprocess
import threading
from urllib.parse import unquote

from .catalog import Catalog
from .clicks import ClickStats
from .db import Database, DatabaseError
from .promotions import PromotionError, PromotionManager, identity
from .provider import ProviderClient
from .settings import Settings
from .sync import SyncManager
from .short_links import ShortLinks
from .orders import Reports
from .effects import Effects
from .actors import resolve_actor
from .content_tools import ContentTools
from .media_accounts import MediaAccounts
from .material_jobs import MaterialJobs
from .material_picker import MaterialPicker, parse_keys
from .material_intake import MaterialIntake
from .material_provider import MoboBoost, ProviderError, RateLimited, Unavailable


def public_run(run):
    if run is None:
        return None
    # This shared progress response must never expand with the private run ledger.
    # In particular resume_actor carries the same user identifiers as actor.
    fields = ("id", "run_id", "status", "stage", "created_at", "started_at",
              "finished_at", "updated_at", "total_pages", "fetched_pages", "compared_rows", "verified", "error")
    row = {key: run[key] for key in fields if key in run}
    aliases = {"total_rows": "total", "processed_rows": "processed", "inserted": "new_count",
               "updated": "updated_count", "listed": "listed_count", "delisted": "delisted_count"}
    for output, source in aliases.items():
        row[output] = run.get(source, 0)
    row["unchanged"] = max(0, row["processed_rows"] - row["inserted"] - row["updated"])
    return row


class Application:
    def __init__(self, settings, db=None, provider=None, sync=None, promotions=None, short_links=None, reports=None):
        self.settings = settings
        self.db = db or Database(settings)
        self.provider = provider or ProviderClient(settings)
        self.catalog = Catalog(settings, self.db)
        self.promotions = promotions or PromotionManager(settings, self.db, self.provider)
        self.promotions.recover()
        self.sync = sync or SyncManager(settings, self.db, self.provider)
        self.short_links = short_links if short_links is not None else ShortLinks(settings, self.db, self.promotions)
        self.clicks = ClickStats(settings)
        self.reports = reports if reports is not None else Reports(settings, db=self.db, provider=self.provider)
        self.effects = Effects(settings, self.reports, self.clicks)
        self.content = ContentTools(settings, self.catalog, self.provider)
        self._media = None
        self._media_lock = threading.Lock()
        self._materials = None
        self.picker = MaterialPicker(MoboBoost(url_limits=lambda: self.materials))
        self._materials_lock = threading.Lock()
        if (settings.data_dir / 'media-accounts' / 'registrations.sqlite3').exists():
            self.media

    @property
    def media(self):
        with self._media_lock:
            if self._media is None:
                self._media = MediaAccounts(self.settings, self.db, self.provider)
            return self._media

    @property
    def materials(self):
        with self._materials_lock:
            if self._materials is None:
                self._materials = MaterialJobs(self.settings)
            return self._materials

    def dispatch(self, request):
        method, path = request.get("method"), request.get("path", "")
        actor = request.get("actor") or {}
        identity(self.settings.institution_user_id, actor)
        query, body = request.get("query") or {}, request.get("body") or {}
        if method == "GET" and path == "/recent-ids":
            return 200, self.db.recent_catalog_ids(query.get("kind"))
        if method == 'GET' and path == '/recommendations':
            return 200, self.content.recommendations(query)
        if path == '/media-accounts/preview' and method == 'POST':
            return 200, self.media.preview(actor, body)
        if path == '/media-accounts':
            if method == 'GET':
                return 200, self.media.list(actor, query)
            if method == 'POST':
                return 202, self.media.submit(actor, body)
        resolve = re.fullmatch(r'/media-accounts/([0-9a-f]{64})/resolve', path)
        if resolve and method == 'POST':
            return 200, self.media.resolve(actor, resolve.group(1), body)
        materials = re.fullmatch(r'/dramas/([^/]{1,192})/materials(?:/(choices|preview|picked|select))?', path)
        if materials and method in ('GET', 'POST'):
            story, action = unquote(materials.group(1)), materials.group(2)
            if not story.strip() or len(story) > 64 or '/' in story or any(ord(c) < 32 for c in story):
                raise ValueError('剧目 ID 无效')
            lang = query.get('lang_id')
            if method == 'GET' and not action:
                return 200, {'run': self.materials.latest(story, lang), 'reused': False}
            if body:
                raise ValueError('素材归属由当前剧目和登录人确定')
            # A stale client must never silently submit the entire story or ratio.
            if method == 'POST' and action in (None, 'select'):
                return 409, {'error': 'picker_required', 'message': '请刷新剧库后勾选要下载的素材'}
            if (method, action) not in (('GET','choices'), ('POST','preview'), ('POST','picked')):
                return 404, {'error': 'not_found', 'message': '接口不存在'}
            if not str(lang or '').isdigit():
                return 400, {'error':'language_missing', 'message':'请选择有效的剧目语种'}
            try:
                keys = parse_keys(query.get('keys'), single=action=='preview') if action != 'choices' else []
                drama = self.catalog.detail(story)
                if not drama or str(drama['story_id']) != story:
                    return 404, {'error':'not_found', 'message':'未找到该短剧'}
                if str(lang) != str(drama.get('lang_id')):
                    return 409, {'error':'language_changed', 'message':'剧目语种已变化，请刷新剧库后重试'}
                snapshot = self.picker.choices(drama, refresh=action=='choices' and query.get('refresh')=='1')
                if action == 'preview':
                    refresh = query.get('refresh') == '1'
                    if not refresh:
                        asset, = self.picker.select(snapshot, keys)
                        request = self.materials.confirmed_request(drama, asset)
                        if request:
                            url = MaterialIntake(self.settings, db=self.db).preview_url(drama, request)
                            if url:
                                return 200, {'key': keys[0], 'url': url, 'source': 'library'}
                    url = self.picker.preview(snapshot, keys[0], refresh=refresh)
                    return 200, {'key': keys[0], 'url': url, 'source': 'mobo'}
                if action == 'picked':
                    selected = self.picker.select(snapshot, keys)
                    return 202, self.materials.start_picked(drama, actor, selected, snapshot['counts'])
                states, can_add = self.materials.choice_states(drama, actor)
                cards = [dict(card, **states.get(card['key'], {})) for card in snapshot['cards']]
                return 200, {'story_id':story, 'lang_id':int(lang), 'choices':cards, 'can_add':can_add,
                             'ratio_counts':snapshot['counts'], 'omitted':snapshot['omitted'],
                             'url_retry_at':self.materials.url_retry_at(),
                             'run':self.materials.latest(story, lang)}
            except RateLimited as exc:
                return 429, {'error':'mobo_wait', 'message':str(exc), 'retry_after':exc.delay}
            except Unavailable as exc:
                return 409, {'error':'no_material', 'message':str(exc)}
            except ProviderError as exc:
                return 503, {'error':'mobo_unavailable', 'message':str(exc)}
            except PromotionError as exc:
                return exc.status, {'error': exc.code, 'message': str(exc)}
        episodes = re.fullmatch(r'/dramas/([^/]{1,192})/episodes', path)
        if episodes and method == 'GET':
            story = unquote(episodes.group(1))
            if not story or len(story) > 64 or any(ord(c) < 32 for c in story):
                raise ValueError('剧目 ID 无效')
            return 200, self.content.episodes(story, refresh=query.get('refresh') == '1')
        if method == 'GET' and path == '/reports':
            if query.get('view') == 'effects':
                return 200, self.effects.query(query, actor)
            if query.get('view') == 'clicks':
                return 200, self.clicks.query(query, actor)
            return 200, self.reports.query(query, actor, all_users=actor.get('is_admin') is True)
        if method == 'POST' and path == '/report-sync-runs':
            previous = self.reports.latest()
            scheduled = actor.get('user_id') == 'moboreels-scheduler' and body.get('trigger') == 'scheduled'
            params = {key: body[key] for key in ('date_from','date_to') if key in body}
            run = self.reports.start(params, trigger='scheduled' if scheduled else 'manual', actor=actor)
            return 202, {'run': run, 'reused': bool(previous and previous['run_id']==run['run_id'])}
        if method == 'GET' and path == '/report-sync-runs/latest':
            return 200, {'run': self.reports.latest(), 'last_success_at': self.reports.last_success_at()}
        if method == 'GET' and re.fullmatch(r'/report-sync-runs/[0-9a-f]{32}', path):
            run = self.reports.get(path.rsplit('/',1)[1])
            return (200, {'run': run}) if run else (404, {'error': 'not_found'})
        if method == "GET" and path == "/dramas":
            latest = self.sync.latest() or {}
            generation = (latest.get("run_id") or latest.get("id"), latest.get("status"), latest.get("resume_count", 0))
            data = self.catalog.list(query, cache_generation=generation)
            statuses = self.promotions.statuses(actor, [r["story_id"] for r in data["list"]])
            summaries = {}
            try:
                if self._materials is not None or MaterialJobs.exists(self.settings):
                    summaries = self.materials.summaries(data['list'])
            except (sqlite3.Error, OSError) as exc:
                logging.warning('Material import status temporarily unavailable: %s', type(exc).__name__)
            for row in data["list"]:
                row["promotion_status"] = statuses.get(str(row["story_id"]))
                row['material_run'] = summaries.get((str(row['story_id']), row.get('lang_id')))
            return 200, data
        if path == "/sync-runs" and method == "POST":
            previous = self.sync.latest()
            trigger = "scheduled" if body.get("trigger") == "scheduled" and actor.get("user_id") == "moboreels-scheduler" else "manual"
            run = self.sync.start(trigger, actor)
            return 202, {"run": public_run(run), "reused": bool(previous and previous.get("id") == run.get("id"))}
        if method == "GET" and path == "/sync-runs/latest":
            return 200, {"run": public_run(self.sync.latest()), "last_success_at": self.sync.last_success_at()}
        if method == "GET" and re.fullmatch(r"/sync-runs/[0-9a-f]{32}", path):
            run = self.sync.get(path.rsplit("/", 1)[1])
            return (200, {"run": public_run(run)}) if run else (404, {"error": "not_found", "message": "未找到同步任务"})
        match = re.fullmatch(r"/dramas/([^/]{1,192})(/promotion(?:/short-link)?)?", path)
        if match:
            story = unquote(match.group(1))
            if not story or len(story) > 64 or any(ord(c) < 32 for c in story):
                raise ValueError("剧目ID无效")
            if match.group(2) == '/promotion/short-link':
                if method == 'POST':
                    link = self.short_links.manual(actor, story, query.get('platform'), query.get('destination', 'story'))
                    return 200, {'short_url': link['short_url']}
            elif match.group(2) == '/promotion':
                if method == "GET":
                    return 200, {"promotion": self.promotions.get(actor, story)}
                if method == "POST":
                    result = self.promotions.create(actor, story)
                    return (202 if result["promotion"]["status"] == "creating" else 200), result
            elif method == "GET":
                drama = self.catalog.detail(story)
                if drama is None:
                    return 404, {"error": "not_found", "message": "未找到该短剧"}
                try:
                    promotion = self.promotions.get(actor, story)
                    return 200, {"drama": drama, "promotion": promotion}
                except PromotionError:
                    return 200, {"drama": drama, "promotion": None, "promotion_error": "推广记录暂不可用，可稍后单独查看"}
        return 404, {"error": "not_found", "message": "接口不存在"}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        # No URLs, request bodies, headers or credentials in access logs.
        pass

    def respond(self, status, payload):
        data = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/health":
            self.respond(200, {"ok": True, "service": "moboreels-library"})
        elif self.path.startswith('/m/'):
            record = self.server.app.short_links.redirect_record(self.path.split('?', 1)[0][3:])
            if not record:
                return self.respond(404, {'error': 'not_found'})
            self.send_response(302)
            self.send_header('Location', record['target_url'])
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Referrer-Policy', 'no-referrer')
            self.send_header('Content-Length', '0')
            self.end_headers()
            self.server.app.clicks.record_redirect(record, self.headers)
        else:
            self.respond(404, {"error": "not_found"})

    def do_POST(self):
        if self.path not in ("/internal/dispatch", "/internal/short-links", "/internal/story-metadata", "/internal/actor", "/internal/report-prewarm"):
            return self.respond(404, {"error": "not_found"})
        settings = self.server.app.settings
        supplied = self.headers.get('Authorization', '')
        authorized = bool(settings.internal_token and secrets.compare_digest(supplied, 'Bearer '+settings.internal_token))
        if self.path not in ('/internal/dispatch', '/internal/report-prewarm'):
            macro_token = getattr(settings, 'macro_token', '')
            authorized = authorized or bool(macro_token and secrets.compare_digest(supplied, 'Bearer '+macro_token))
        if not authorized:
            return self.respond(403, {"error": "internal_auth_failed"})
        try:
            self.connection.settimeout(15)
            lengths = self.headers.get_all("Content-Length", [])
            if len(lengths) != 1 or self.headers.get("Transfer-Encoding"):
                raise ValueError("请求格式无效")
            length = int(lengths[0])
            limit = 300000 if self.path == '/internal/dispatch' else 32768
            if not 0 < length <= limit:
                raise ValueError("请求过大")
            envelope = json.loads(self.rfile.read(length).decode("utf-8"))
            if not isinstance(envelope, dict):
                raise ValueError("请求格式无效")
            if self.path == '/internal/report-prewarm':
                status, payload = 200, self.server.app.effects.prewarm_one()
            elif self.path == '/internal/actor':
                status, payload = 200, {'actor': resolve_actor(self.server.app.settings, envelope.get('user_id'), envelope.get('tenant_key'))}
            elif self.path == '/internal/short-links':
                status, payload = 200, self.server.app.short_links.resolve(envelope)
            elif self.path == '/internal/story-metadata':
                story = str(envelope.get('story_id') or '').strip()
                if not story or len(story)>64 or any(ord(c)<32 for c in story):
                    raise ValueError('剧目 ID 无效')
                drama = self.server.app.catalog.detail(story)
                if not drama:
                    status, payload = 404, {'error': 'drama_not_found', 'message': 'Moboreels 剧库中未找到该剧 ID'}
                else:
                    status, payload = 200, {'drama': drama}
            else:
                status, payload = self.server.app.dispatch(envelope)
        except PromotionError as exc:
            status, payload = exc.status, {"error": exc.code, "message": str(exc)}
        except (ValueError, TypeError, UnicodeError):
            status, payload = 400, {"error": "invalid_request", "message": "请求参数无效"}
        except DatabaseError:
            status, payload = 503, {"error": "database_unavailable", "message": "数据库暂不可用，请稍后重试"}
        except Exception as exc:
            logging.error("Moboreels dispatch failed: %s", type(exc).__name__)
            status, payload = 503, {"error": "service_unavailable", "message": "服务暂不可用，请稍后重试"}
        self.respond(status, payload)


def main():
    argparse.ArgumentParser(description="Moboreels library service").parse_args()
    os.umask(0o077)
    settings = Settings.from_env()
    if not all((settings.internal_token, settings.institution_user_id, settings.token, settings.db_user, settings.db_password)):
        raise SystemExit("Moboreels service credentials are incomplete")
    mounted = subprocess.check_output(["findmnt", "-n", "-o", "UUID", "/mnt/data-disk"], text=True).strip()
    if mounted != "3e8ac4e8-7770-456d-9e89-2ec5dd405fa8":
        raise SystemExit("Required data disk is unavailable")
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    process_lock = (settings.data_dir / "service.lock").open("a")
    fcntl.flock(process_lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    app = Application(settings)
    server = ThreadingHTTPServer((settings.bind_host, settings.bind_port), Handler)
    server.daemon_threads = True
    server.app = app
    stop = threading.Event()
    def mirror():
        while not stop.is_set():
            try:
                app.promotions.flush_outbox()
                app.short_links.flush_outbox()
                if app._media is not None:
                    app._media.flush_outbox()
            except Exception as exc:
                logging.warning("promotion outbox retained: %s", type(exc).__name__)
            stop.wait(15)
    threading.Thread(target=mirror, daemon=True, name="promotion-outbox").start()
    try:
        server.serve_forever()
    finally:
        stop.set()
        server.server_close()


if __name__ == "__main__":
    main()
