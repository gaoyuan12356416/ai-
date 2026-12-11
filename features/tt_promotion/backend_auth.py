"""New-app authorization metadata and task-pinned publishing transport.

No new TikTok token enters the promotion process, snapshots, GPU or channel DTO.
"""
from contextlib import contextmanager, closing
from contextvars import ContextVar
from dataclasses import replace
from datetime import datetime, timezone
import json
import logging
import os
import sqlite3
import threading
import time
from urllib.error import HTTPError
from urllib.request import Request, build_opener, ProxyHandler

_sync_lock = threading.Lock()
_syncing, _last_sync, _refresh_again = set(), {}, set()


def request(action, tenant, **body):
    from features.tt_posts.service import GPUClientError
    token = os.environ.get("TT_ACCOUNTS_PUBLISHER_TOKEN", "")
    if not token:
        raise GPUClientError("tt_backend_auth_unavailable", "后台授权服务尚未配置", 503, publish_was_not_created=True)
    req = Request("http://127.0.0.1:18981/internal/channels/" + action,
                  data=json.dumps(dict(body, tenant=tenant)).encode(),
                  headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"})
    try:
        with build_opener(ProxyHandler({})).open(req, timeout=50 if action == "publish" else 25) as response:
            return json.load(response)
    except HTTPError as exc:
        try:
            data = json.load(exc)
        except (ValueError, OSError):
            data = {}
        raise GPUClientError(data.get("error", "tt_backend_auth_error"), data.get("message", "后台授权服务暂不可用"),
                             exc.code, unknown_outcome=action == "publish" and exc.code >= 500,
                             publish_was_not_created=action != "publish" or exc.code < 500) from None
    except (OSError, ValueError):
        raise GPUClientError("tt_backend_auth_unavailable", "暂时无法连接后台授权服务", 503,
                             unknown_outcome=action == "publish", publish_was_not_created=action != "publish") from None


def initialize(path):
    with closing(sqlite3.connect(path, timeout=10)) as db, db:
        if db.execute("SELECT count(*) FROM sqlite_master WHERE name IN ('ttp_backend_binding','ttp_authorization_route')").fetchone()[0] == 2:
            return
        db.execute("BEGIN IMMEDIATE")
        exists = db.execute("SELECT 1 FROM sqlite_master WHERE name='ttp_authorization_route'").fetchone()
        db.execute("""CREATE TABLE IF NOT EXISTS ttp_backend_binding(
                tenant TEXT NOT NULL, channel_id TEXT NOT NULL, payload TEXT NOT NULL,
                updated REAL NOT NULL, PRIMARY KEY(tenant,channel_id))""")
        db.execute("""CREATE TABLE IF NOT EXISTS ttp_authorization_route(
                task_id INTEGER PRIMARY KEY, tenant TEXT NOT NULL, channel_id TEXT NOT NULL,
                provider TEXT NOT NULL, account_id TEXT NOT NULL DEFAULT '', created REAL NOT NULL)""")
        # Existing jobs/receipts retain their original provider even after reauthorization.
        if not exists and db.execute("SELECT 1 FROM sqlite_master WHERE name='tt_auto_task'").fetchone():
            db.execute("""INSERT OR IGNORE INTO ttp_authorization_route(task_id,tenant,channel_id,provider,created)
                SELECT t.id,coalesce(j.tenant,''),t.account_id,'legacy',? FROM tt_auto_task t
                LEFT JOIN ttp_slot s ON s.native_run_id=t.run_id AND s.account_id=t.account_id
                LEFT JOIN ttp_job j ON j.id=s.job_id""", (time.time(),))


def cached(tenant, path):
    with closing(sqlite3.connect(path, timeout=5)) as db:
        return {aid: json.loads(raw) for aid, raw in db.execute(
            "SELECT channel_id,payload FROM ttp_backend_binding WHERE tenant=?", (tenant,))}


def legacy_identities():
    try:
        with open("/mnt/data-disk/tt-channel-identities/legacy.json", encoding="utf-8") as src:
            return json.load(src)
    except (OSError, ValueError):
        return None


def synchronize(tenant, path, facts, status):
    """Use public metadata for discovery and live creator identity for every legacy binding."""
    from .channels import _accounts_request
    try:
        with closing(sqlite3.connect(path, timeout=5)) as db:
            hints = {str(a): str(u).lower() for a, u in db.execute(
                "SELECT account_id,creator_username FROM ttp_public_receipt WHERE creator_username<>''")}
        index = legacy_identities()
        source = {str(r.get("source_account_id") or r["account_id"]): r for r in facts["items"]}
        live = {}
        for new in status.get("unbound", []):
            username = new["username"].lstrip("@").lower()
            # Include removed and never-selected channels. A profile or nickname is
            # only a hint; a failed positive match must not create a duplicate.
            if not username:
                request("register", tenant, account_id=new["id"], verified_username="")
                continue
            indexed = {aid for aid, r in (index or {}).items() if r["username"] == username
                       or (not r["username"] and r.get("name") == new["display_name"])}
            candidates = indexed | {aid for aid, r in source.items()
                                    if not (index or {}).get(aid, {}).get("username")
                                    or hints.get(aid) == username
                                    or (r.get("account_name") or r.get("display_name")) == new["display_name"]}
            unresolved = index is None or facts.get("account_source_available") is False
            matches = []
            for aid in sorted(candidates):
                old = source.get(aid, {})
                if not old.get("publish_eligible"):
                    unresolved = True
                    continue
                try:
                    if aid not in live:
                        live[aid] = _accounts_request("/creator-info", {"source_account_id": aid})["item"]["creator_username"].lstrip("@").lower()
                    if live[aid] == username:
                        matches.append((aid, old))
                except Exception as exc:
                    unresolved = True
                    logging.getLogger(__name__).warning("TT channel identity check deferred for %s: %s", aid, type(exc).__name__)
            try:
                if len(matches) == 1:
                    aid, old = matches[0]
                    request("bind", tenant, channel_id=aid, account_id=new["id"], verified_username=username,
                            legacy_identity=old.get("external_account_id") or old.get("username") or "")
                elif not matches and not unresolved:
                    request("register", tenant, account_id=new["id"], verified_username=username)
            except Exception as exc:
                logging.getLogger(__name__).warning("TT channel registration deferred: %s", type(exc).__name__)
        snapshot(tenant, path, sync=False)
    except Exception as exc:
        logging.getLogger(__name__).warning("TT authorization matching deferred: %s", type(exc).__name__)
    finally:
        with _sync_lock:
            _syncing.discard(tenant)
            _last_sync[tenant] = time.monotonic()
            again = tenant in _refresh_again
            _refresh_again.discard(tenant)
        if again:
            snapshot(tenant, path, facts, notified=True)


def add_authorized_members(db, tenant, rows):
    directory = db.execute("SELECT account_ids_json FROM promotion_channel_directory WHERE tenant=?", (tenant,)).fetchone()
    if not directory:
        return
    members = set(json.loads(directory[0]))
    additions = {r["channel_id"]: r["last_authorized_at"] for r in rows
                 if r.get("directory_authorized", r["backend_authorized"]) and r["channel_id"] not in members}
    if not additions:
        return
    for aid, removed in db.execute("SELECT account_id,updated_at FROM promotion_channel_setting "
                                   "WHERE tenant=? AND enabled=0", (tenant,)):
        if aid in additions and datetime.fromisoformat(removed).timestamp() >= additions[aid]:
            del additions[aid]
    if additions:
        from .channels import seed_new_channel_policies
        stamp = datetime.now(timezone.utc).isoformat()
        seed_new_channel_policies(db, tenant, additions, "tt-accounts", stamp)
        db.execute("UPDATE promotion_channel_directory SET account_ids_json=?,updated_by=?,updated_at=? WHERE tenant=?",
                   (json.dumps(sorted(members.union(additions))), "tt-accounts", stamp, tenant))


def snapshot(tenant, path, facts=None, *, sync=True, notified=False):
    initialize(path)
    status = request("status", tenant)
    with closing(sqlite3.connect(path, timeout=10)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        for row in status["items"]:
            db.execute("INSERT OR REPLACE INTO ttp_backend_binding VALUES(?,?,?,?)",
                       (tenant, row["channel_id"], json.dumps(row), time.time()))
        if status["items"]:
            add_authorized_members(db, tenant, status["items"])
    if sync and facts and status.get("unbound"):
        with _sync_lock:
            if notified and tenant in _syncing:
                _refresh_again.add(tenant)
            if tenant not in _syncing and (notified or time.monotonic() - _last_sync.get(tenant, -1000) >= 60):
                _syncing.add(tenant)
                threading.Thread(target=synchronize, args=(tenant, path, facts, status), daemon=True).start()
    return {r["channel_id"]: r for r in status["items"]}


def metadata(actor, path, facts):
    try:
        return snapshot(actor["tenant_key"], path, facts), ""
    except Exception as exc:
        logging.getLogger(__name__).warning("TT backend authorization status unavailable: %s", type(exc).__name__)
        try:
            return cached(actor["tenant_key"], path), "后台授权状态暂未刷新"
        except sqlite3.Error:
            return {}, "后台授权状态暂未刷新"


def fields(row=None, error=""):
    if row:
        return dict({k: row[k] for k in ("authorization_source", "authorization_status", "backend_authorized")},
                    backend_username=row["username"])
    return dict(authorization_source="legacy", authorization_status="unknown" if error else "pending",
                backend_authorized=None if error else False)


def route_for_task(path, task):
    initialize(path)
    with closing(sqlite3.connect(path, timeout=10)) as db:
        db.row_factory = sqlite3.Row
        row = db.execute("SELECT * FROM ttp_authorization_route WHERE task_id=?", (task.id,)).fetchone()
        if row:
            return dict(row)
        slot = db.execute("""SELECT j.tenant FROM ttp_slot s JOIN ttp_job j ON j.id=s.job_id
            WHERE s.native_run_id=? AND s.account_id=?""", (task.run_id, task.account_id)).fetchone()
    tenant = slot["tenant"] if slot else ""
    if not tenant:
        raise ValueError("promotion task tenant missing")
    bindings, error = metadata({"tenant_key": tenant}, path, None)
    bound = bindings.get(task.account_id)
    # A disconnected binding stays on the new provider. Never silently resurrect the old grant.
    provider = "backend" if bound else "legacy"
    with closing(sqlite3.connect(path, timeout=10)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("INSERT OR IGNORE INTO ttp_authorization_route VALUES(?,?,?,?,?,?)",
                   (task.id, tenant, task.account_id, provider, bound["account_id"] if bound else "", time.time()))
        return dict(db.execute("SELECT * FROM ttp_authorization_route WHERE task_id=?", (task.id,)).fetchone())


class BusinessGPU:
    def __init__(self, delegate, route, task):
        self.delegate, self.route, self.task = delegate, route, task

    def __getattr__(self, key):
        return getattr(self.delegate, key)

    def call(self, action, args, **body):
        from features.tt_posts.service import GPUClientError
        if args.get("source_account_id") != self.task.account_id:
            raise GPUClientError("tt_identity_mismatch", "频道身份不匹配", 409, publish_was_not_created=True)
        result = request(action, self.route["tenant"], channel_id=self.task.account_id,
                         account_id=self.route["account_id"], job_id=args["job_id"], **body)
        if action in ("publish", "reconcile") and not result.get("publish_id"):
            raise GPUClientError("tt_backend_outcome_unknown" if result.get("unknown_outcome") else "tt_backend_publish_failed",
                                 "原发布结果待核对，未重复提交" if result.get("unknown_outcome") else "TikTok 拒绝发布，请核对原回执",
                                 409, unknown_outcome=bool(result.get("unknown_outcome")),
                                 publish_was_not_created=not result.get("unknown_outcome"))
        return result

    def creator_info(self, **args):
        return {"job_id": args["job_id"], "source_account_id": args["source_account_id"],
                "creator_info": self.call("creator", args)}

    def publish(self, **args):
        from .channels import public_accounts, with_backend_accounts
        from features.tt_posts.service import GPUClientError
        try:
            facts = public_accounts()
            account = next((r for r in facts["items"] if str(r.get("source_account_id") or r.get("account_id")) == self.task.account_id), {})
            if not account:
                status = request("status", self.route["tenant"])
                binding = next((r for r in status["items"] if r["channel_id"] == self.task.account_id
                                and r["account_id"] == self.route["account_id"]), None)
                if binding and binding.get("native_channel"):
                    facts = with_backend_accounts(facts, {self.task.account_id: binding})
                    account = facts["items"][-1]
        except Exception:
            raise GPUClientError("tt_account_metadata_unavailable", "暂时无法核对频道限制", 503, publish_was_not_created=True) from None
        if (facts.get("account_source_available") is False or account.get("is_active") != 1 or
                account.get("account_status") != 2 or account.get("disable_publish") or account.get("is_deleted")):
            raise GPUClientError("tt_account_restricted", "频道当前不允许发布", 409, publish_was_not_created=True)
        return self.call("publish", args, queue=args["queue"], video_url=self.task.prepared_media_url,
                         sha256=self.task.prepared_output_sha256, duration=self.task.prepared_duration_sec)

    def reconcile(self, **args):
        return self.call("reconcile", args, publish_id=self.task.publish_id)


def wrap_executor(executor, path):
    """Reuse selection/preparation/ledgers; choose a credential-bound transport per task."""
    from .pub_native import ReceiptGPU
    initialize(path)
    routing = ContextVar("tt_authorization_route", default=None)
    original_route = type(executor)._video_route_for_task
    source = executor.account_source

    class Credentials:
        # An opaque, non-secret marker. BusinessGPU never sends this to TikTok/GPU.
        def reveal_access_token(self):
            return "handled-by-tt-accounts-sidecar"

    class Source:
        def __getattr__(self, name):
            return getattr(source, name)

        @contextmanager
        def publish_credentials(self, aid):
            selected = routing.get()
            if selected and selected["channel_id"] == aid and selected["provider"] == "backend":
                yield Credentials()
            else:
                with source.publish_credentials(aid) as creds:
                    yield creds

    def video_route(self, task):
        selected = route_for_task(path, task)
        routing.set(selected)
        route = original_route(self, task)
        if selected["provider"] != "backend":
            return route
        gpu = route.gpu_client
        delegate = gpu.delegate if isinstance(gpu, ReceiptGPU) else gpu
        return replace(route, gpu_client=ReceiptGPU(BusinessGPU(delegate, selected, task), path, task))

    # copy(self), used by native selection, must bind this method to its copied phase.
    class BoundExecutor(type(executor)):
        _video_route_for_task = video_route

    executor.account_source = Source()
    executor.__class__ = BoundExecutor
    return executor
