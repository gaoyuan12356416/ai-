"""Additive SQLite ledger, immutable template versions, schedules and leases."""

from __future__ import annotations

from features.fb_video_publish import moboreels as moboreels_fb

import json
import random
import re
import sqlite3
import threading
from bisect import bisect_left
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence

from .links import FBPostLinkError, build_short_url, build_w2a_url
from .strategy import daily_capacity, in_slot, planned_time, cooldown_content_ids, diverse_candidates
from features import social_random_schedule as target_daily
from . import target_schedule, upcoming, release_coverage, drama_limit
from . import page_caption
from . import mobo_allocation, pool_balance
from .mobo_paid_metrics import priority as mobo_paid_priority
from . import explicit_publish
from .video_template import ready_original, ready_media_sql
from .effects import ensure_schema as ensure_effect_schema, load_scores, choose_material
from .languages import page_language
from .profile_selection import Decision, load_profiles
from .profile_material import choose_profile_material
from .material_quota import MaterialQuota, candidate_depth
from features.hit_drama_target import content_ids as target_content_ids
from .repositories import MaterialRepository, PagePoolRepository
from .validation import config_hash, expected_version, normalize_template_payload
from features.fb_video_publish.guards import automatic_block, manual_block, manual_excluded_materials, prepare_available, install_backstops


UTC = timezone.utc
BEIJING = timezone(timedelta(hours=8))


class StoreError(RuntimeError):
    def __init__(self, code: str, message: str, status: int = 400):
        self.code, self.status = code, status
        super().__init__(message)


@dataclass(frozen=True)
class ActorScope:
    user_id: str
    name: str
    is_admin: bool
    owner_user_id: str

    @classmethod
    def from_payload(cls, value: Any) -> "ActorScope":
        if not isinstance(value, Mapping) or set(value) != {"user_id", "name", "is_admin", "owner_user_id"}:
            raise StoreError("invalid_request", "操作人范围无效", 400)
        owner = str(value.get("owner_user_id") or "").strip()
        admin = value.get("is_admin") is True
        if not admin and (not owner.isdigit() or owner == "0"):
            raise StoreError("fb_auto_owner_mapping_missing", "当前账号未唯一映射到Page池负责人", 403)
        return cls(str(value.get("user_id") or "")[:128], str(value.get("name") or "")[:200], admin, owner)


def utc_now() -> datetime:
    return datetime.now(UTC)


def utc_iso(value: Optional[datetime] = None) -> str:
    current = value or utc_now()
    if current.tzinfo is None:
        current = current.replace(tzinfo=UTC)
    return current.astimezone(UTC).isoformat(timespec="seconds")


def _loads(value: Any, fallback: Any) -> Any:
    try:
        return json.loads(str(value))
    except (TypeError, ValueError):
        return fallback


class _ClosingConnection(sqlite3.Connection):
    def __exit__(self, exc_type, exc_value, traceback):
        try:
            return super().__exit__(exc_type, exc_value, traceback)
        finally:
            self.close()


class FBAutoPostStore:
    def __init__(self, path: str | Path, *, now_fn=utc_now, rng: random.Random | None = None, max_late_seconds: int = 600, initialize_storage: bool = True):
        self.path = str(path)
        self.now_fn, self.rng = now_fn, rng or random.SystemRandom()
        self.max_late_seconds = int(max_late_seconds)
        self._lock = threading.RLock()
        if initialize_storage:
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
            self.ensure_storage()
        else:
            if not Path(self.path).is_file():raise ValueError('existing_metric_database_required')
            with self.connect() as conn:
                tables={row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if not {'fb_auto_metric_generation','fb_auto_metric_daily','fb_auto_metric_active_pointer'} <= tables:
                raise ValueError('existing_metric_schema_required')

    def connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=30, isolation_level=None, factory=_ClosingConnection)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA busy_timeout=30000")
        return conn

    def ensure_storage(self) -> None:
        schema = """
        CREATE TABLE IF NOT EXISTS pipeline_canonical_hold(source_key TEXT PRIMARY KEY,cutoff TEXT NOT NULL,reason TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS fb_auto_template(
          id INTEGER PRIMARY KEY AUTOINCREMENT,name TEXT NOT NULL,status TEXT NOT NULL DEFAULT 'disabled',
          current_version INTEGER NOT NULL DEFAULT 1,owner_user_id TEXT NOT NULL DEFAULT '',scope_is_admin INTEGER NOT NULL DEFAULT 0,
          created_by TEXT NOT NULL DEFAULT '',created_name TEXT NOT NULL DEFAULT '',created_at_utc TEXT NOT NULL,updated_at_utc TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS fb_auto_template_version(
          template_id INTEGER NOT NULL,version INTEGER NOT NULL,config_json TEXT NOT NULL,config_sha256 TEXT NOT NULL,
          created_by TEXT NOT NULL DEFAULT '',created_at_utc TEXT NOT NULL,PRIMARY KEY(template_id,version),
          FOREIGN KEY(template_id) REFERENCES fb_auto_template(id)
        );
        CREATE TABLE IF NOT EXISTS fb_auto_schedule_plan(
          template_id INTEGER NOT NULL,template_version INTEGER NOT NULL,local_date TEXT NOT NULL,times_json TEXT NOT NULL,
          created_at_utc TEXT NOT NULL,PRIMARY KEY(template_id,template_version,local_date)
        );
        CREATE TABLE IF NOT EXISTS fb_auto_run(
          id INTEGER PRIMARY KEY AUTOINCREMENT,template_id INTEGER NOT NULL,template_version INTEGER NOT NULL,
          slot_key TEXT NOT NULL,trigger_type TEXT NOT NULL,status TEXT NOT NULL,config_json TEXT NOT NULL,
          total_pages INTEGER NOT NULL DEFAULT 0,publishable_pages INTEGER NOT NULL DEFAULT 0,missing_token_pages INTEGER NOT NULL DEFAULT 0,
          queued_tasks INTEGER NOT NULL DEFAULT 0,skipped_tasks INTEGER NOT NULL DEFAULT 0,created_at_utc TEXT NOT NULL,completed_at_utc TEXT NOT NULL DEFAULT '',
          UNIQUE(template_id,slot_key)
        );
        CREATE TABLE IF NOT EXISTS fb_auto_due_slot(
          id INTEGER PRIMARY KEY AUTOINCREMENT,template_id INTEGER NOT NULL,template_version INTEGER NOT NULL,
          slot_key TEXT NOT NULL,planned_publish_at_utc TEXT NOT NULL,status TEXT NOT NULL DEFAULT 'pending',
          lease_owner TEXT NOT NULL DEFAULT '',lease_expires_at_utc TEXT NOT NULL DEFAULT '',run_id INTEGER,
          error_code TEXT NOT NULL DEFAULT '',created_at_utc TEXT NOT NULL,updated_at_utc TEXT NOT NULL,
          UNIQUE(template_id,slot_key)
        );
        CREATE TABLE IF NOT EXISTS fb_auto_due_target_snapshot(
          due_slot_id INTEGER PRIMARY KEY,template_id INTEGER NOT NULL,template_version INTEGER NOT NULL,
          slot_key TEXT NOT NULL,trigger_type TEXT NOT NULL,planned_publish_at_utc TEXT NOT NULL,
          expected_pages INTEGER NOT NULL,page_ids_json TEXT NOT NULL,captured_at_utc TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS fb_auto_scheduler_state(
          state_key TEXT PRIMARY KEY,watermark_minute_utc TEXT NOT NULL,updated_at_utc TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS fb_auto_metric_generation(
          id INTEGER PRIMARY KEY AUTOINCREMENT,generation_key TEXT NOT NULL UNIQUE,platform INTEGER NOT NULL,
          metric_date TEXT NOT NULL,product TEXT NOT NULL,status TEXT NOT NULL,row_count INTEGER NOT NULL DEFAULT 0,
          checksum TEXT NOT NULL DEFAULT '',refreshed_at_utc TEXT NOT NULL,created_at_utc TEXT NOT NULL,ready_at_utc TEXT NOT NULL DEFAULT '',
          error_code TEXT NOT NULL DEFAULT '',error_message TEXT NOT NULL DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS fb_auto_metric_daily(
          generation_id INTEGER NOT NULL,content_id TEXT NOT NULL,material_id TEXT NOT NULL,
          spend TEXT NOT NULL,af_revenue0 TEXT NOT NULL,PRIMARY KEY(generation_id,content_id,material_id),
          FOREIGN KEY(generation_id) REFERENCES fb_auto_metric_generation(id)
        );
        CREATE TABLE IF NOT EXISTS fb_auto_metric_active_pointer(
          platform INTEGER NOT NULL,metric_date TEXT NOT NULL,product TEXT NOT NULL,generation_id INTEGER NOT NULL,
          activated_at_utc TEXT NOT NULL,PRIMARY KEY(platform,metric_date,product),
          FOREIGN KEY(generation_id) REFERENCES fb_auto_metric_generation(id)
        );
        CREATE TABLE IF NOT EXISTS fb_auto_run_page(
          run_id INTEGER NOT NULL,page_id TEXT NOT NULL,group_id TEXT NOT NULL,group_ids_json TEXT NOT NULL DEFAULT '[]',owner_user_id TEXT NOT NULL,
          timezone TEXT NOT NULL DEFAULT '',language TEXT NOT NULL DEFAULT '',eligible_token_count INTEGER NOT NULL DEFAULT 0,
          snapshot_status TEXT NOT NULL,skip_reason TEXT NOT NULL DEFAULT '',PRIMARY KEY(run_id,page_id)
        );
        CREATE TABLE IF NOT EXISTS fb_auto_task(
          id INTEGER PRIMARY KEY AUTOINCREMENT,run_id INTEGER NOT NULL,template_id INTEGER NOT NULL,template_version INTEGER NOT NULL,
          page_id TEXT NOT NULL,group_id TEXT NOT NULL,status TEXT NOT NULL,skip_reason TEXT NOT NULL DEFAULT '',
          material_id TEXT NOT NULL DEFAULT '',content_id TEXT NOT NULL DEFAULT '',media_url TEXT NOT NULL DEFAULT '',message_text TEXT NOT NULL DEFAULT '',
          short_url TEXT NOT NULL DEFAULT '',long_url TEXT NOT NULL DEFAULT '',
          lease_owner TEXT NOT NULL DEFAULT '',lease_expires_at_utc TEXT NOT NULL DEFAULT '',attempt_count INTEGER NOT NULL DEFAULT 0,
          graph_post_id TEXT NOT NULL DEFAULT '',error_code TEXT NOT NULL DEFAULT '',error_message TEXT NOT NULL DEFAULT '',unknown_outcome INTEGER NOT NULL DEFAULT 0,
          created_at_utc TEXT NOT NULL,started_at_utc TEXT NOT NULL DEFAULT '',completed_at_utc TEXT NOT NULL DEFAULT '',UNIQUE(run_id,page_id)
        );
        CREATE TABLE IF NOT EXISTS fb_auto_publish_ledger(
          task_id INTEGER PRIMARY KEY,page_id TEXT NOT NULL,material_id TEXT NOT NULL,status TEXT NOT NULL,
          graph_post_id TEXT NOT NULL DEFAULT '',definite_attempts INTEGER NOT NULL DEFAULT 0,unknown_outcome INTEGER NOT NULL DEFAULT 0,
          error_code TEXT NOT NULL DEFAULT '',created_at_utc TEXT NOT NULL,updated_at_utc TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS fb_auto_publish_attempt(
          id INTEGER PRIMARY KEY AUTOINCREMENT,task_id INTEGER NOT NULL,sequence INTEGER NOT NULL,
          credential_id TEXT NOT NULL DEFAULT '',fb_user_id TEXT NOT NULL DEFAULT '',result_kind TEXT NOT NULL,
          error_code TEXT NOT NULL DEFAULT '',trace_id TEXT NOT NULL DEFAULT '',created_at_utc TEXT NOT NULL,
          UNIQUE(task_id,sequence)
        );
        CREATE INDEX IF NOT EXISTS idx_fb_auto_task_claim ON fb_auto_task(status,id);
        CREATE INDEX IF NOT EXISTS idx_fb_auto_page_material ON fb_auto_task(page_id,material_id,created_at_utc);
        CREATE INDEX IF NOT EXISTS idx_fb_auto_run_created ON fb_auto_run(created_at_utc,id);
        CREATE INDEX IF NOT EXISTS idx_fb_auto_due_claim ON fb_auto_due_slot(status,planned_publish_at_utc,id);
        """
        with self.connect() as conn:
            conn.executescript(schema)
            upcoming.ensure_schema(conn)
            ensure_effect_schema(conn)
            target_daily.ensure_schema(conn, now=self.now_fn())
            columns = {row[1] for row in conn.execute("PRAGMA table_info(fb_auto_run_page)")}
            if "group_ids_json" not in columns:
                conn.execute("ALTER TABLE fb_auto_run_page ADD COLUMN group_ids_json TEXT NOT NULL DEFAULT '[]'")
            self._ensure_columns(conn, "fb_auto_run", {
                "planned_publish_at_utc": "TEXT NOT NULL DEFAULT ''",
                "metric_generation_ids_json": "TEXT NOT NULL DEFAULT '[]'",
                "schedule_policy": "TEXT NOT NULL DEFAULT ''",
                "video_template": "TEXT NOT NULL DEFAULT ''",
            })
            self._ensure_columns(conn, "fb_auto_task", {
                "moboreels_json": "TEXT NOT NULL DEFAULT '{}'",
                "planned_publish_at_utc": "TEXT NOT NULL DEFAULT ''",
                "schedule_policy": "TEXT NOT NULL DEFAULT ''",
                "video_template": "TEXT NOT NULL DEFAULT ''",
                "gpu_job_id": "TEXT NOT NULL DEFAULT ''",
                "source_media_url": "TEXT NOT NULL DEFAULT ''",
                "prepared_media_url": "TEXT NOT NULL DEFAULT ''",
                "prepared_sha256": "TEXT NOT NULL DEFAULT ''",
                "media_selection_kind": "TEXT NOT NULL DEFAULT ''",
                "prepared_size_bytes": "INTEGER NOT NULL DEFAULT 0",
                "prepared_duration_seconds": "TEXT NOT NULL DEFAULT ''",
                "prepared_profile": "TEXT NOT NULL DEFAULT ''",
                "prepared_at_utc": "TEXT NOT NULL DEFAULT ''",
                "selection_json": "TEXT NOT NULL DEFAULT '{}'",
                "recovery_until_utc": "TEXT NOT NULL DEFAULT ''",
                "next_prepare_at_utc": "TEXT NOT NULL DEFAULT ''",
                "next_reconcile_at_utc": "TEXT NOT NULL DEFAULT ''",
                "short_url": "TEXT NOT NULL DEFAULT ''",
                "long_url": "TEXT NOT NULL DEFAULT ''",
            })
            self._ensure_columns(conn, "fb_auto_due_slot", {
                "schedule_policy": "TEXT NOT NULL DEFAULT ''", "available_at_utc": "TEXT NOT NULL DEFAULT ''",
                "trigger_type": "TEXT NOT NULL DEFAULT 'auto'", "candidate_json": "TEXT",
                "error_message": "TEXT NOT NULL DEFAULT ''",
            })
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("DROP INDEX IF EXISTS uq_fb_auto_active_page")
            conn.execute("DROP INDEX IF EXISTS uq_fb_auto_unresolved_page")
            conn.execute("DROP INDEX IF EXISTS uq_fb_auto_active_page_slot")
            conn.execute("DROP INDEX IF EXISTS uq_fb_auto_execution_page")
            conn.execute("CREATE UNIQUE INDEX uq_fb_auto_active_page_slot ON fb_auto_task(page_id,planned_publish_at_utc) WHERE status IN ('planned','preparing','ready','running','submitted')")
            conn.execute("CREATE UNIQUE INDEX uq_fb_auto_execution_page ON fb_auto_task(page_id) WHERE status='running'")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_fb_auto_page_content ON fb_auto_task(page_id,content_id,planned_publish_at_utc)")
            install_backstops(conn)
            migration_now = utc_iso(self.now_fn())
            legacy_runs = [int(row[0]) for row in conn.execute("SELECT DISTINCT run_id FROM fb_auto_task WHERE status='ready' AND TRIM(prepared_at_utc)=''")]
            conn.execute(
                "UPDATE fb_auto_task SET status='skipped',skip_reason='fb_auto_legacy_ready_unverified',error_code='fb_auto_legacy_ready_unverified',error_message='历史成片缺少可验证的制作完成时间，已安全终止且不会发布',lease_owner='',lease_expires_at_utc='',completed_at_utc=? WHERE status='ready' AND TRIM(prepared_at_utc)=''",
                (migration_now,),
            )
            for run_id in legacy_runs:
                self._refresh_run(conn, run_id, migration_now)
            conn.commit()

    @staticmethod
    def _ensure_columns(conn: sqlite3.Connection, table: str, columns: Mapping[str, str]) -> None:
        existing = {str(row[1]) for row in conn.execute(f"PRAGMA table_info({table})")}
        for name, definition in columns.items():
            if name not in existing:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {definition}")

    @staticmethod
    def _scope_clause(actor: ActorScope, alias: str = "t") -> tuple[str, tuple[Any, ...]]:
        return ("", ()) if actor.is_admin else (f" AND {alias}.owner_user_id=?", (actor.owner_user_id,))

    def _template_row(self, conn: sqlite3.Connection, template_id: int, actor: ActorScope) -> sqlite3.Row:
        clause, params = self._scope_clause(actor)
        row = conn.execute(f"SELECT t.*,v.config_json,v.config_sha256 FROM fb_auto_template t JOIN fb_auto_template_version v ON v.template_id=t.id AND v.version=t.current_version WHERE t.id=? AND t.status<>'deleted'{clause}", (template_id,) + params).fetchone()
        if row is None:
            raise StoreError("fb_auto_template_not_found", "自动发布模板不存在", 404)
        return row

    @staticmethod
    def _template_dto(row: Mapping[str, Any]) -> Dict[str, Any]:
        return {"id": int(row["id"]), "name": row["name"], "status": row["status"], "version": int(row["current_version"]), "owner_user_id": row["owner_user_id"], "scope_is_admin": bool(row["scope_is_admin"]), "config": _loads(row["config_json"], {}), "config_sha256": row["config_sha256"], "created_at_utc": row["created_at_utc"], "updated_at_utc": row["updated_at_utc"]}

    def create_template(self, raw: Any, actor: ActorScope, resolved_source: Optional[Mapping[str, str]] = None) -> Dict[str, Any]:
        config, now = normalize_template_payload(raw), utc_iso(self.now_fn())
        if resolved_source:
            for key in ("app_id", "product", "metric_product", "metric_platform", "material_data_source"):
                if key in resolved_source: config[key] = resolved_source[key]
        with self._lock, self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            cur = conn.execute("INSERT INTO fb_auto_template(name,status,current_version,owner_user_id,scope_is_admin,created_by,created_name,created_at_utc,updated_at_utc) VALUES(?,'disabled',1,?,?,?,?,?,?)", (config["name"], actor.owner_user_id, int(actor.is_admin), actor.user_id, actor.name, now, now))
            template_id = int(cur.lastrowid)
            encoded = json.dumps(config, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            conn.execute("INSERT INTO fb_auto_template_version VALUES(?,?,?,?,?,?)", (template_id, 1, encoded, config_hash(config), actor.user_id, now))
            conn.commit()
            return self._template_dto(self._template_row(conn, template_id, actor))

    def copy_template(self, template_id: int, actor: ActorScope, version: Any) -> Dict[str, Any]:
        expected, now = expected_version(version), utc_iso(self.now_fn())
        with self._lock, self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            source = self._template_row(conn, template_id, actor)
            if int(source["current_version"]) != expected:
                raise StoreError("fb_auto_template_version_conflict", "模板版本已变化，请刷新后重试", 409)
            config = _loads(source["config_json"], {})
            config["name"] = str(source["name"])[:117] + " 副本"
            encoded = json.dumps(config, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            cur = conn.execute("INSERT INTO fb_auto_template(name,status,current_version,owner_user_id,scope_is_admin,created_by,created_name,created_at_utc,updated_at_utc) VALUES(?,'disabled',1,?,?,?,?,?,?)",
                               (config["name"], actor.owner_user_id, int(actor.is_admin), actor.user_id, actor.name, now, now))
            copied_id = int(cur.lastrowid)
            conn.execute("INSERT INTO fb_auto_template_version VALUES(?,?,?,?,?,?)",
                         (copied_id, 1, encoded, config_hash(config), actor.user_id, now))
            conn.commit()
            return self._template_dto(self._template_row(conn, copied_id, actor))

    def delete_template(self, template_id: int, actor: ActorScope, version: Any) -> Dict[str, Any]:
        expected, now = expected_version(version), utc_iso(self.now_fn())
        clause, params = self._scope_clause(actor)
        with self._lock, self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(f"SELECT t.* FROM fb_auto_template t WHERE t.id=?{clause}",
                               (template_id,) + params).fetchone()
            if row is None:
                raise StoreError("fb_auto_template_not_found", "模板不存在", 404)
            if int(row["current_version"]) != expected:
                raise StoreError("fb_auto_template_version_conflict", "模板版本已变化，请刷新后重试", 409)
            if row["status"] != "deleted":
                upcoming.cancel(self,conn,template_id,now,'fb_auto_template_deleted')
                conn.execute("""UPDATE fb_auto_due_slot SET status='cancelled',error_code='fb_auto_template_deleted',
                    lease_owner='',lease_expires_at_utc='',updated_at_utc=?
                    WHERE template_id=? AND candidate_json IS NOT NULL AND status IN ('pending','preparing')""",
                    (now, template_id))
                conn.execute("UPDATE fb_auto_template SET status='deleted',updated_at_utc=? WHERE id=?", (now, template_id))
            conn.commit()
        return {"ok": True, "template_id": template_id, "deleted": True}

    def update_template(self, template_id: int, raw: Any, actor: ActorScope, version: Any, resolved_source: Optional[Mapping[str, str]] = None) -> Dict[str, Any]:
        config, expected, now = normalize_template_payload(raw), expected_version(version), utc_iso(self.now_fn())
        if resolved_source:
            for key in ("app_id", "product", "metric_product", "metric_platform", "material_data_source"):
                if key in resolved_source: config[key] = resolved_source[key]
        with self._lock, self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = self._template_row(conn, template_id, actor)
            if int(row["current_version"]) != expected:
                raise StoreError("fb_auto_template_version_conflict", "模板已被其他人更新，请刷新后重试", 409)
            if "max_pages_per_material" not in raw:
                existing_config = _loads(row["config_json"], {})
                if "max_pages_per_material" in existing_config:
                    config["max_pages_per_material"] = existing_config["max_pages_per_material"]
            new_version = expected + 1
            encoded = json.dumps(config, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            conn.execute("INSERT INTO fb_auto_template_version VALUES(?,?,?,?,?,?)", (template_id, new_version, encoded, config_hash(config), actor.user_id, now))
            # Editing only publishes a new configuration version. Accepted runs,
            # task leases/receipts and the operator's automatic switch stay intact.
            conn.execute("UPDATE fb_auto_template SET name=?,current_version=?,updated_at_utc=? WHERE id=?", (config["name"], new_version, now, template_id))
            # Unclaimed legacy automatic intentions may be rebuilt from the new
            # settings; accepted manual work and frozen target-day plans may not.
            conn.execute(
                "UPDATE fb_auto_due_slot SET status='missed',error_code='fb_auto_due_slot_template_changed',lease_owner='',lease_expires_at_utc='',updated_at_utc=? WHERE template_id=? AND template_version<>? AND schedule_policy<>'target_midnight_v1' AND trigger_type='auto' AND status='pending'",
                (now, template_id, new_version),
            )
            conn.commit()
            return self._template_dto(self._template_row(conn, template_id, actor))

    def set_template_status(self, template_id: int, enabled: bool, actor: ActorScope, version: Any, *, preserve_unsubmitted_before_utc: str | None = None) -> Dict[str, Any]:
        expected, now = expected_version(version), utc_iso(self.now_fn())
        preserve_cutoff = None
        if preserve_unsubmitted_before_utc is not None:
            try:
                if enabled or not isinstance(preserve_unsubmitted_before_utc, str):
                    raise ValueError
                cutoff = datetime.fromisoformat(preserve_unsubmitted_before_utc.replace("Z", "+00:00"))
                if cutoff.tzinfo is None or cutoff.utcoffset() is None:
                    raise ValueError
                preserve_cutoff = cutoff.astimezone(UTC).isoformat()
            except (TypeError, ValueError, OverflowError):
                raise StoreError("invalid_request", "保护未提交任务的截止时间必须为含时区的ISO时间，且仅支持停用操作", 400) from None
        with self._lock, self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = self._template_row(conn, template_id, actor)
            if int(row["current_version"]) != expected:
                raise StoreError("fb_auto_template_version_conflict", "模板版本冲突", 409)
            if preserve_cutoff is not None:
                # Keep the preservation check and disable under the same write lock:
                # a concurrent manual enqueue/worker claim must see the disabled state.
                task_conflict = conn.execute(
                    "SELECT 1 FROM fb_auto_task x LEFT JOIN fb_auto_run r ON r.id=x.run_id WHERE x.template_id=? AND ("
                    "x.status IN ('preparing','running') OR (x.status IN ('queued','planned','ready') AND ("
                    "r.trigger_type='manual' OR julianday(x.planned_publish_at_utc) IS NULL OR julianday(x.planned_publish_at_utc)<julianday(?)))) LIMIT 1",
                    (template_id, preserve_cutoff),
                ).fetchone()
                due_conflict = conn.execute(
                    "SELECT 1 FROM fb_auto_due_slot WHERE template_id=? AND (status='preparing' OR (status='pending' AND ("
                    "trigger_type='manual' OR julianday(planned_publish_at_utc) IS NULL OR julianday(planned_publish_at_utc)<julianday(?)))) LIMIT 1",
                    (template_id, preserve_cutoff),
                ).fetchone()
                waiting_conflict = conn.execute("""SELECT 1 FROM fb_auto_mobo_wait w JOIN fb_auto_run r ON r.id=w.run_id
                    WHERE r.template_id=? AND (r.trigger_type='manual' OR w.original_due<?) LIMIT 1""",
                    (template_id,preserve_cutoff)).fetchone()
                if task_conflict or due_conflict or waiting_conflict:
                    raise StoreError("fb_auto_disable_unsubmitted_conflict", "模板存在执行中、手动或保护截止时间之前的未提交任务，本次未停用或修改任务，请等待完成后重试", 409)
            if not enabled and conn.execute("SELECT 1 FROM fb_auto_task WHERE template_id=? AND status='running' LIMIT 1", (template_id,)).fetchone():
                raise StoreError("fb_auto_template_running_change_denied", "模板存在正在向Meta提交的任务，请等待发布结果落账后再停用", 409)
            if not enabled:
                conn.execute(
                    "UPDATE fb_auto_due_slot SET status='pending',error_code='fb_auto_due_slot_template_disabled',lease_owner='',lease_expires_at_utc='',available_at_utc=?,updated_at_utc=? WHERE template_id=? AND trigger_type='auto' AND status='preparing'",
                    (now, now, template_id),
                )
                manual_runs = [
                    int(item[0])
                    for item in conn.execute(
                        f"SELECT DISTINCT x.run_id FROM fb_auto_task x JOIN fb_auto_run r ON r.id=x.run_id WHERE x.template_id=? AND r.trigger_type='manual' AND NOT {explicit_publish.independent_run_sql()} AND x.status IN ('planned','preparing','ready')",
                        (template_id,),
                    )
                ]
                conn.execute(
                    "UPDATE fb_auto_due_slot SET status='failed',error_code='fb_auto_manual_template_disabled',lease_owner='',lease_expires_at_utc='',available_at_utc='',updated_at_utc=? WHERE template_id=? AND trigger_type='manual' AND candidate_json IS NULL AND status IN ('pending','preparing')",
                    (now, template_id),
                )
                conn.execute(
                    f"UPDATE fb_auto_task SET status='skipped',skip_reason='fb_auto_manual_template_disabled',error_code='fb_auto_manual_template_disabled',error_message='模板已停用，手动执行任务已取消',lease_owner='',lease_expires_at_utc='',next_prepare_at_utc='',completed_at_utc=? WHERE id IN (SELECT x.id FROM fb_auto_task x JOIN fb_auto_run r ON r.id=x.run_id WHERE x.template_id=? AND r.trigger_type='manual' AND NOT {explicit_publish.independent_run_sql()} AND x.status IN ('planned','preparing','ready'))",
                    (now, template_id),
                )
                for run_id in manual_runs:
                    self._refresh_run(conn, run_id, now)
            if not enabled:
                upcoming.cancel(self,conn,template_id,now,'fb_auto_manual_template_disabled',manual_only=True)
            target_status = "enabled" if enabled else "disabled"
            if row["status"] != target_status:
                conn.execute("UPDATE fb_auto_template SET status=?,updated_at_utc=? WHERE id=?", (target_status, now, template_id))
            conn.commit()
            return self._template_dto(self._template_row(conn, template_id, actor))

    def enabled_group_conflicts(self, template_id: int, group_ids: Sequence[str]) -> List[Dict[str, Any]]:
        wanted = set(str(item) for item in group_ids)
        conflicts: List[Dict[str, Any]] = []
        with self.connect() as conn:
            rows = conn.execute("SELECT t.id,t.name,v.config_json FROM fb_auto_template t JOIN fb_auto_template_version v ON v.template_id=t.id AND v.version=t.current_version WHERE t.status='enabled' AND t.id<>?", (template_id,)).fetchall()
        for row in rows:
            overlap = sorted(wanted.intersection(_loads(row["config_json"], {}).get("group_ids", [])))
            if overlap:
                conflicts.append({"template_id": int(row["id"]), "template_name": row["name"], "group_ids": overlap})
        return conflicts

    def enabled_template_sources(self, exclude_template_id: int) -> List[Dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute("SELECT t.id,t.name,t.current_version,t.owner_user_id,t.scope_is_admin,v.config_json FROM fb_auto_template t JOIN fb_auto_template_version v ON v.template_id=t.id AND v.version=t.current_version WHERE t.status='enabled' AND t.id<>? ORDER BY t.id", (exclude_template_id,)).fetchall()
        return [{"template_id": int(row["id"]), "template_version": int(row["current_version"]), "template_name": row["name"], "owner_user_id": row["owner_user_id"], "scope_is_admin": bool(row["scope_is_admin"]), "config": _loads(row["config_json"], {})} for row in rows]

    def list_templates(self, actor: ActorScope, *, status: str = "", query: str = "", limit: int = 50, offset: int = 0) -> Dict[str, Any]:
        clause, params = self._scope_clause(actor)
        filters, values = ["t.status<>'deleted'" + clause], list(params)
        if status:
            if status not in {"enabled", "disabled"}:
                raise StoreError("invalid_request", "模板状态筛选无效", 400)
            filters.append("t.status=?"); values.append(status)
        if query:
            filters.append("t.name LIKE ? ESCAPE '\\'"); values.append("%" + query.replace("%", "\\%").replace("_", "\\_") + "%")
        where = " AND ".join(filters)
        with self.connect() as conn:
            total = int(conn.execute(f"SELECT COUNT(*) FROM fb_auto_template t WHERE {where}", values).fetchone()[0])
            rows = conn.execute(f"SELECT t.*,v.config_json,v.config_sha256 FROM fb_auto_template t JOIN fb_auto_template_version v ON v.template_id=t.id AND v.version=t.current_version WHERE {where} ORDER BY t.id DESC LIMIT ? OFFSET ?", values + [limit, offset]).fetchall()
        return {"ok": True, "items": [self._template_dto(row) for row in rows], "total": total, "limit": limit, "offset": offset}

    def get_template(self, template_id: int, actor: ActorScope) -> Dict[str, Any]:
        with self.connect() as conn:
            item = self._template_dto(self._template_row(conn, template_id, actor))
            today = self.now_fn().astimezone(BEIJING).date().isoformat()
            rows = conn.execute("SELECT local_date FROM social_random_day WHERE source_key=? AND local_date>=? ORDER BY local_date LIMIT 2", (target_schedule.source_key(template_id), today)).fetchall()
            item["target_daily_plans"] = []
            for row in rows:
                plan = target_daily.get_day_plan(conn, target_schedule.source_key(template_id), row[0])
                # The editor needs Page IDs and local times, not internal slot bindings
                # or a second copy of the frozen configuration for every day.
                item["target_daily_plans"].append({
                    "local_date": plan["local_date"],
                    "config_version": plan["config_version"],
                    "targets": [{"target_id": target["target_id"], "times": target["times"]}
                                for target in plan["targets"]],
                })
            return item

    def _cooldown_material_ids(self, conn: sqlite3.Connection, page_id: str, days: int) -> set[str]:
        active = ("planned", "preparing", "ready", "queued", "running", "submitted", "unknown")
        historical = ("published", "failed_without_retry")
        placeholders = ",".join("?" for _ in active)
        sql = f"SELECT DISTINCT material_id FROM fb_auto_task WHERE page_id=? AND material_id<>'' AND (status IN ({placeholders}) OR unknown_outcome=1"
        params: List[Any] = [page_id, *active]
        if days > 0:
            history_placeholders = ",".join("?" for _ in historical)
            sql += f" OR (status IN ({history_placeholders}) AND created_at_utc>=?)"
            params.extend((*historical, utc_iso(self.now_fn() - timedelta(days=days))))
        sql += ")"
        manual_cutoff = utc_iso(self.now_fn() - timedelta(days=days)) if days > 0 else ""
        uncertain_ledger = {str(row[0]) for row in conn.execute(
            "SELECT material_id FROM fb_auto_publish_ledger WHERE page_id=? AND (status='unknown' OR unknown_outcome=1)", (page_id,))}
        return ({str(row[0]) for row in conn.execute(sql, params)} | uncertain_ledger
                | manual_excluded_materials(conn, page_id, manual_cutoff))

    @staticmethod
    def _message(config: Mapping[str, Any], material: Any, short_url: str = "", *, strict_length: bool = False) -> str:
        if moboreels_fb.contains(config.get("message_template")):
            from dataclasses import asdict
            return moboreels_fb.render_auto(config["message_template"], asdict(material), short_url)
        replacements = {
            "drama_name": material.drama_name,
            "material_name": material.material_name,
            "content_id": material.content_id,
            "desc": getattr(material, "drama_description", ""),
            "url": short_url,
        }
        text = re.sub(
            r"\{\{(drama_name|material_name|content_id|desc|url)\}\}",
            lambda match: str(replacements[match.group(1)] or ""),
            str(config["message_template"]),
        )
        if (short_url or strict_length) and len(text) > 5000:
            raise StoreError("fb_auto_message_length_invalid", "宏展开后的发布文案超过5000字符，未创建任务", 409)
        return text[:5000]

    @staticmethod
    def _link_values(page: Any, material: Any, task_id: int, timestamp: int) -> tuple[str, str]:
        try:
            short_url = build_short_url(task_id)
            long_url = build_w2a_url({
                "username": page.page_id,
                "timestamp": timestamp,
                "material_language": material.language,
                "drama_name": material.drama_name or material.content_id,
                "tag": getattr(material, "material_tag", "") or "FBauto",
                "task_id": task_id,
                "page_name": getattr(page, "page_name", "") or page.page_id,
                "page_id": page.page_id,
                "material_name": material.material_name or material.material_id,
                "material_id": material.material_id,
                "content_id": material.content_id,
            })
            return short_url, long_url
        except FBPostLinkError as exc:
            raise StoreError(exc.code, str(exc), exc.status) from None

    def _validate_due_claim(
        self,
        conn: sqlite3.Connection,
        *,
        template_id: int,
        slot_key: str,
        trigger_type: str,
        expected_template_version: int,
        expected_due_id: int | None,
        expected_due_lease_owner: str | None,
        expected_due_lease_expires_at_utc: str | None,
    ) -> sqlite3.Row:
        due = conn.execute(
            "SELECT id,status,template_version,trigger_type,error_code,lease_owner,lease_expires_at_utc,created_at_utc FROM fb_auto_due_slot WHERE template_id=? AND slot_key=?",
            (template_id, slot_key),
        ).fetchone()
        paused = (
            trigger_type == "auto"
            and due is not None
            and due["status"] == "pending"
            and due["error_code"] == "fb_auto_due_slot_template_disabled"
        )
        if paused:
            raise StoreError("fb_auto_due_slot_template_disabled", "模板停用已撤销本次自动计划；重新启用后可重新领取", 409)
        if (due is None or due["status"] != "preparing"
                or int(due["template_version"]) != int(expected_template_version)
                or str(due["trigger_type"] or "auto") != trigger_type
                or (expected_due_id is not None and int(due["id"]) != int(expected_due_id))):
            raise StoreError("fb_auto_due_slot_template_changed", "执行计划已取消或版本已变化，不再创建发布任务", 409)
        if ((expected_due_lease_owner is not None and str(due["lease_owner"] or "") != str(expected_due_lease_owner))
                or (expected_due_lease_expires_at_utc is not None and str(due["lease_expires_at_utc"] or "") != str(expected_due_lease_expires_at_utc))
                or not str(due["lease_expires_at_utc"] or "")
                or str(due["lease_expires_at_utc"]) <= utc_iso(self.now_fn())):
            raise StoreError("fb_auto_due_slot_lease_superseded", "计划租约已过期或被其他worker接管，本次结果不再落账", 409)
        return due

    def snapshot_due_targets(self, *, due_slot_id: int, template_id: int, template_version: int,
                             slot_key: str, trigger_type: str, planned_publish_at_utc: str,
                             page_ids: Sequence[str]) -> None:
        """Immutable reporting-only first target snapshot, including known empty sets."""
        targets = sorted(set(str(page_id) for page_id in page_ids))
        with self._lock, self.connect() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO fb_auto_due_target_snapshot(due_slot_id,template_id,template_version,slot_key,trigger_type,planned_publish_at_utc,expected_pages,page_ids_json,captured_at_utc) VALUES(?,?,?,?,?,?,?,?,?)",
                (int(due_slot_id), int(template_id), int(template_version), slot_key, trigger_type,
                 planned_publish_at_utc, len(targets), json.dumps(targets), utc_iso(self.now_fn())),
            )

    def create_run(self, template_id: int, slot_key: str, trigger_type: str, actor: ActorScope, pages: PagePoolRepository, materials: MaterialRepository, *, planned_publish_at_utc: str = "", expected_template_version: int | None = None, expected_due_id: int | None = None, expected_due_lease_owner: str | None = None, expected_due_lease_expires_at_utc: str | None = None, max_publishable_pages: int | None = None, max_jobs_per_slot: int | None = None, max_daily_jobs: int | None = None, hit_drama: Mapping[str, Any] | None = None, upcoming_claim: upcoming.Claim | None = None) -> Dict[str, Any]:
        if trigger_type not in {"auto", "manual"} or not slot_key or len(slot_key) > 120:
            raise StoreError("invalid_request", "运行触发参数无效", 400)
        if upcoming_claim and not hit_drama:
            hit_drama = _loads(upcoming_claim.run['config_json'], {}).get('hit_drama_publish')
        submitted_pool = (hit_drama or {}).get("candidate_pool")
        if hit_drama:
            from .hit_drama import receipt
            with self.connect() as conn:
                self._template_row(conn, template_id, actor)
                existing_hit = None if upcoming_claim else receipt(conn, template_id, slot_key, hit_drama['request'])
                if existing_hit:
                    return existing_hit
        with self.connect() as conn:
            template = dict(self._template_row(conn, template_id, actor))
            target_slot = target_schedule.parse_slot(slot_key) if trigger_type == "auto" else None
            frozen_execution = expected_template_version is not None and (not hit_drama or expected_due_id is not None or target_slot or upcoming_claim is not None)
            if frozen_execution:
                frozen = conn.execute("SELECT config_json FROM fb_auto_template_version WHERE template_id=? AND version=?", (template_id, expected_template_version)).fetchone()
                if frozen is None:
                    raise StoreError("fb_auto_due_slot_template_changed", "冻结模板版本不存在", 409)
                template.update(current_version=int(expected_template_version), config_json=frozen[0])
                if upcoming_claim is not None:
                    template['config_json'] = upcoming_claim.run['config_json']
            if expected_template_version is not None and int(template["current_version"]) != int(expected_template_version):
                raise StoreError("fb_auto_due_slot_template_changed", "模板版本已变化，原计划时隙不再执行", 409)
            if expected_template_version is not None and template["status"] != "enabled" and not hit_drama:
                code = "fb_auto_due_slot_template_disabled" if trigger_type == "auto" else "fb_auto_due_slot_template_changed"
                raise StoreError(code, "模板已停用，自动计划已暂停；重新启用后可在迟到宽限内继续" if trigger_type == "auto" else "模板已停用，手动执行计划已取消", 409)
            catalog_trigger = None
            leased_plan = expected_template_version is not None and (not hit_drama or expected_due_id is not None) and upcoming_claim is None
            if leased_plan:
                due_row = self._validate_due_claim(
                    conn, template_id=template_id, slot_key=slot_key, trigger_type=trigger_type,
                    expected_template_version=int(expected_template_version), expected_due_id=expected_due_id,
                    expected_due_lease_owner=expected_due_lease_owner,
                    expected_due_lease_expires_at_utc=expected_due_lease_expires_at_utc,
                )
                # Explicit pools keep their original targeted catalog lookup.
                if not hit_drama:
                    catalog_trigger = due_row['created_at_utc']
            if trigger_type == "auto" and (
                template["status"] != "enabled"
                or expected_template_version is None
            ):
                raise StoreError("fb_auto_due_slot_template_changed", "模板已停用或版本已变化，原计划时隙不再执行", 409)
            # Resolve expired workers before evaluating Page reservations.
            self.maintenance_tick()
            config = _loads(template["config_json"], {})
            if hit_drama:
                config['hit_drama_publish'] = dict(hit_drama)
                config[explicit_publish.MARKER] = True
                template['config_json'] = json.dumps(config, ensure_ascii=False)
            scope_admin, scope_owner = bool(template["scope_is_admin"]), str(template["owner_user_id"])
            existing = conn.execute("SELECT id FROM fb_auto_run WHERE template_id=? AND slot_key=?", (template_id, slot_key)).fetchone()
            if existing and expected_template_version is None:
                return {"ok": True, "run_id": int(existing[0]), "idempotent": True}
            if existing and upcoming_claim is None and conn.execute(
                    'SELECT 1 FROM fb_auto_mobo_plan WHERE run_id=?',(existing[0],)).fetchone():
                return {"ok": True, "run_id": int(existing[0]), "idempotent": True}
            # Freeze the first observed target set before Page and material preflight.
            # Reuse the same Page read below; audit data never drives publication.
            page_rows = pages.list_pages(config["group_ids"], is_admin=scope_admin, owner_user_id=scope_owner)
            if hit_drama and hit_drama.get('match_policy'):
                from .hit_profile import filter_pages
                page_rows = filter_pages(page_rows, hit_drama)
            if expected_due_id is not None:
                self.snapshot_due_targets(
                    due_slot_id=expected_due_id, template_id=template_id,
                    template_version=int(template["current_version"]), slot_key=slot_key,
                    trigger_type=trigger_type, planned_publish_at_utc=planned_publish_at_utc or utc_iso(self.now_fn()),
                    page_ids=[page.page_id for page in page_rows],
                )
        legacy = pages.legacy_conflicts(config["group_ids"])
        if legacy:
            error = StoreError("fb_auto_legacy_queue_conflict", "所选Page池仍被旧版自动发布队列占用", 409)
            error.conflicts = legacy
            raise error
        # Only explicit one-off callers supply a batch budget. Scheduled and
        # ordinary manual plans still require an eligible Page in both reads.
        bounded = any(limit is not None for limit in (max_publishable_pages, max_jobs_per_slot, max_daily_jobs))
        require_eligible = upcoming_claim is None and (trigger_type == "auto" or expected_template_version is not None or bounded)

        def checked_page_counts(rows):
            publishable = sum(page.eligible_token_count > 0 for page in rows)
            if require_eligible:
                if not rows:
                    raise StoreError("fb_auto_page_pool_empty", "所选Page池当前没有有效Page，未创建空运行", 409)
                if not publishable:
                    raise StoreError("fb_auto_page_pool_unpublishable", "所选Page池当前没有可发布Page，未创建运行", 409)
            if bounded:
                daily_jobs = daily_capacity(config, rows)
                if ((max_publishable_pages is not None and publishable > int(max_publishable_pages))
                        or (max_jobs_per_slot is not None and publishable > int(max_jobs_per_slot))
                        or (max_daily_jobs is not None and daily_jobs > int(max_daily_jobs))):
                    raise StoreError("fb_auto_capacity_exceeded", f"运行前容量复核失败：可发布Page {publishable}/{max_publishable_pages or '-'}，本模板单批任务 {publishable}/{max_jobs_per_slot or '-'}，本模板每日任务 {daily_jobs}/{max_daily_jobs or '-'}", 409)
            return len(rows), publishable

        checked_page_counts(page_rows)
        source_pages = upcoming_claim.scoped(page_rows) if upcoming_claim else page_rows
        paid_priority = mobo_paid_priority(config)
        automatic = not (hit_drama or config.get('hit_drama_publish') or config.get('hit_material_publish'))
        pool_kind = submitted_pool['pool']['kind'] if submitted_pool and not hit_drama.get('match_policy') else None
        balance_pool = pool_kind in ('material', 'drama')
        with self.connect() as conn:
            max_reserved = 0 if paid_priority else max(
                (len(self._cooldown_material_ids(conn, p.page_id, int(config['cooldown_days']))) for p in source_pages),
                default=0)
            caption_snapshot=page_caption.load(conn,template['created_by'],[p.page_id for p in source_pages])
            # Explicit operator requests retain their targeted catalog contract.
            depths = {} if hit_drama else drama_limit.depths(conn, source_pages, config)
        candidate_limit, per_drama = candidate_depth(config, len(page_rows), max_reserved)
        if pool_kind == 'material' and per_drama:
            # An explicit list has at most 200 IDs. Keep even the 21st edit of a title.
            per_drama = max(per_drama, len(submitted_pool['pool']['ids']))
        profile_supported = paid_priority or ((not hit_drama or bool(submitted_pool)) and str(config.get('app_id')) == '1479')
        profile_snapshot = load_profiles([p.page_id for p in page_rows]) if profile_supported else ({'pages': {}}, {})
        profile_identity = [template_id, int(template['current_version']), slot_key]
        profile_enabled = profile_supported and any(not Decision(p.page_id, profile_identity, profile_snapshot).reason for p in page_rows)
        caption_languages={page.page_id:page_language(page.language) for page in page_rows}
        mobo_plan = upcoming_claim.plan if upcoming_claim else None
        dw_plan = None
        if release_coverage.applies(config, trigger_type, hit_drama):
            dw_plan, lookup = release_coverage.discover(materials, config, self.now_fn(), target_slot, mobo_plan)
            mobo_plan = None
            # Bound copies per drama before the repository's global truncation.
            per_drama = per_drama or 20
            candidate_limit = min(5000, max(candidate_limit, len(dw_plan['stories'])*per_drama))
        # Prelaunch runs decide which titles must be held as each Page is
        # inserted. Paid Mobo runs have their own portrait-aware matching.
        balance_pool = balance_pool or (automatic and not paid_priority and dw_plan is None)
        if mobo_plan is None and (not hit_drama or submitted_pool) and upcoming.enabled(config):
            mobo_plan = upcoming.discover(materials,config,self.now_fn())
        if mobo_plan is not None and submitted_pool:
            from features.publish_candidate_pool import allowed_content
            allowed_stories = set(allowed_content(submitted_pool, catalog='moboreels'))
            mobo_plan = dict(mobo_plan, stories={key: value for key, value in mobo_plan['stories'].items() if key in allowed_stories})
        page_reviews = upcoming.reviews(materials,mobo_plan,[page_language(p.language) for p in source_pages],self.now_fn())
        source_config = dict(config, _mobo_reviews=page_reviews) if mobo_plan is not None else config
        if dw_plan is not None:
            source_config = dict(config, _dw_plan=dw_plan, _window_metadata=lookup)
        catalog_seconds = 3300
        if expected_due_lease_expires_at_utc:
            remaining = (datetime.fromisoformat(expected_due_lease_expires_at_utc) - self.now_fn()).total_seconds()
            # Leave the Page refresh and atomic queue insert inside the same lease.
            catalog_seconds = max(1, min(6900, int(remaining) - 300))
        candidate_snapshots = page_caption.candidate_snapshots({**source_config,'_candidate_limit':candidate_limit,
            '_balance_drama_pool':pool_kind == 'drama' or automatic,
            '_automatic_depth':len(page_rows) + max_reserved if automatic else 0,
            '_candidate_per_drama':per_drama, '_drama_depths':depths,
            '_catalog_seconds':catalog_seconds, '_catalog_trigger':catalog_trigger,
            '_catalog_manual':trigger_type == 'manual',
            '_profile_selection':paid_priority or profile_enabled,
            '_page_caption_description':page_caption.needs_description(caption_snapshot)},source_pages,materials,caption_snapshot)
        metric_generation_ids=sorted({value for snapshot in candidate_snapshots.values() for value in snapshot.metric_generation_ids})
        # Refresh membership, language and authorization after the catalog read.
        legacy = pages.legacy_conflicts(config["group_ids"])
        if legacy:
            error = StoreError("fb_auto_legacy_queue_conflict", "所选Page池仍被旧版自动发布队列占用", 409)
            error.conflicts = legacy
            raise error
        page_rows = pages.list_pages(config["group_ids"], is_admin=scope_admin, owner_user_id=scope_owner)
        if hit_drama and hit_drama.get('match_policy'):
            from .hit_profile import filter_pages
            page_rows = filter_pages(page_rows, hit_drama)
        if any(page_language(page.language) and (page.page_id not in candidate_snapshots or
                page_language(page.language)!=caption_languages.get(page.page_id)) for page in (upcoming_claim.scoped(page_rows) if upcoming_claim else page_rows)):
            raise StoreError("fb_auto_page_language_changed", "Page语言在计划期间变化，请重试", 409)
        total, publishable = checked_page_counts(page_rows)
        slot_times = None
        if not target_slot and (config.get('page_daily_limits') or 'default_daily_count' in config):
            slot_date = datetime.fromisoformat(planned_publish_at_utc or utc_iso(self.now_fn())).astimezone(BEIJING).date().isoformat()
            slot_times = self.schedule_times(template_id, int(template['current_version']), config, slot_date)
        with self.connect() as conn:
            effect_scores = load_scores(conn, config, self.now_fn())
        now_dt = self.now_fn()
        now = utc_iso(now_dt)
        link_timestamp = int(now_dt.timestamp())
        missing = total - publishable
        with self._lock, self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            existing = conn.execute("SELECT id FROM fb_auto_run WHERE template_id=? AND slot_key=?", (template_id, slot_key)).fetchone()
            current = conn.execute("SELECT status,current_version FROM fb_auto_template WHERE id=?", (template_id,)).fetchone()
            if current is None or current["status"] == "deleted" or (not frozen_execution and expected_template_version is not None and int(current["current_version"]) != int(expected_template_version)):
                raise StoreError("fb_auto_due_slot_template_changed", "模板已停用或版本已变化，原计划时隙不再执行", 409)
            if current["status"] != "enabled" and (trigger_type == "auto" or (expected_template_version is not None and not hit_drama)):
                code = "fb_auto_due_slot_template_disabled" if trigger_type == "auto" else "fb_auto_due_slot_template_changed"
                raise StoreError(code, "模板已停用，自动计划已暂停；重新启用后可在迟到宽限内继续" if trigger_type == "auto" else "模板已停用，手动执行计划已取消", 409)
            if leased_plan:
                self._validate_due_claim(
                    conn, template_id=template_id, slot_key=slot_key, trigger_type=trigger_type,
                    expected_template_version=int(expected_template_version), expected_due_id=expected_due_id,
                    expected_due_lease_owner=expected_due_lease_owner,
                    expected_due_lease_expires_at_utc=expected_due_lease_expires_at_utc,
                )
            if existing and hit_drama and not upcoming_claim:
                result = receipt(conn, template_id, slot_key, hit_drama['request'])
                conn.commit()
                return result
            if upcoming_claim:
                if not existing or int(existing[0]) != upcoming_claim.run['id']:
                    raise StoreError('fb_auto_mobo_wait_identity','等待新剧的原运行已变化',409)
                claimed_pages = upcoming.owned(conn,upcoming_claim,self.now_fn())
                if not claimed_pages:
                    return {"ok": True,"run_id": int(existing[0]),"idempotent": True}
                page_rows = [p for p in upcoming_claim.scoped(page_rows) if p.page_id in claimed_pages]
            elif existing:
                conn.commit()
                return {"ok": True, "run_id": int(existing[0]), "idempotent": True}
            # Independent Page/material reservations replace the former whole-template backlog gate.
            publish_at = planned_publish_at_utc or now
            target_times = {}
            if target_slot:
                day, ordinal = target_slot
                day_plan = target_schedule.ensure_plan(conn, template_id, int(template["current_version"]), config, day, [p.page_id for p in page_rows], now=now_dt)
                config = day_plan["config"]
                for target in day_plan["targets"]:
                    if ordinal < len(target["slots"]):
                        slot = target["slots"][ordinal]
                        target_times[target["target_id"]] = utc_iso(datetime.fromisoformat(slot["scheduled_at"].replace("Z", "+00:00")))
                page_rows = [p for p in page_rows if p.page_id in target_times and not (target_daily.slot_binding(conn, target_schedule.source_key(template_id), day, p.page_id, ordinal) or {}).get("native_id")]
                total = len(page_rows)
                publishable = sum(p.eligible_token_count > 0 for p in page_rows)
                missing = total - publishable
            queued, skipped, waiting = 0, 0, 0
            if upcoming_claim:
                run_id = int(existing[0])
                absent = claimed_pages.difference(p.page_id for p in page_rows)
                upcoming.finish_absent(conn,run_id,absent)
                skipped += len(absent)
            else:
                cur = conn.execute("INSERT INTO fb_auto_run(template_id,template_version,slot_key,trigger_type,status,config_json,total_pages,publishable_pages,missing_token_pages,created_at_utc,planned_publish_at_utc,metric_generation_ids_json,video_template) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)", (template_id, int(template["current_version"]), slot_key, trigger_type, "queued", template["config_json"], total, publishable, missing, now, publish_at, json.dumps(metric_generation_ids), str(config["video_template"])))
                run_id = int(cur.lastrowid)
                if target_slot:
                    conn.execute("UPDATE fb_auto_run SET schedule_policy=? WHERE id=?", (target_daily.POLICY, run_id))
                if mobo_plan is not None or dw_plan is not None:
                    conn.execute('INSERT INTO fb_auto_mobo_plan(run_id,plan_json) VALUES(?,?)',
                                 (run_id,json.dumps(dw_plan or mobo_plan,ensure_ascii=False)))
            if upcoming_claim and dw_plan is not None:
                conn.execute('UPDATE fb_auto_mobo_plan SET plan_json=? WHERE run_id=?',
                             (json.dumps(dw_plan, ensure_ascii=False), run_id))
            def page_context(page):
                language=page_language(page.language)
                task_publish_at = target_times[page.page_id] if target_slot else planned_time(config, page.page_id, slot_key, publish_at, manual=trigger_type=="manual")
                original_due = upcoming_claim.pages[page.page_id]['original_due'] if upcoming_claim else task_publish_at
                if mobo_plan is not None or dw_plan is not None:
                    task_publish_at = max(original_due,now)
                slot_allowed = True if target_slot else in_slot(config, page.page_id, slot_key, manual=trigger_type=="manual", times=slot_times)
                pre_reason = (automatic_block(conn, page.page_id) or manual_block(conn, page.page_id)
                              or ("" if language else "fb_auto_page_language_missing"))
                if not pre_reason and not slot_allowed:
                    pre_reason = "fb_auto_page_frequency_limit"
                if not pre_reason and mobo_plan is not None and trigger_type == 'auto' and upcoming.day_full(
                        conn,template_id,page.page_id,config,max(task_publish_at,now)):
                    pre_reason = 'fb_auto_page_frequency_limit'
                return language, task_publish_at, original_due, pre_reason

            # Final Page guards, run-wide assignments and task inserts share
            # one transaction, including continuations of an upcoming run.
            quota = MaterialQuota(config, conn, run_id if upcoming_claim else None,
                                  track_usage=balance_pool or automatic)
            coverage = None
            if paid_priority or balance_pool or dw_plan is not None:
                contexts = {p.page_id: page_context(p) for p in page_rows}
            if dw_plan is not None:
                coverage = release_coverage.Coverage(conn, run_id, dw_plan, page_rows, contexts, now, template_id, config)
            if balance_pool:
                eligible_contexts = {p.page_id: contexts[p.page_id] for p in page_rows
                                     if p.eligible_token_count > 0 and not contexts[p.page_id][3]}
                batch_picks = pool_balance.allocate(
                    self, conn, config, eligible_contexts, candidate_snapshots, caption_snapshot,
                    profile_snapshot, profile_identity, now, quota=quota, materials=materials,
                    slot_key=slot_key, scores=effect_scores, candidate_limit=candidate_limit)
            elif paid_priority:
                publish_times = {p.page_id: contexts[p.page_id][1] for p in page_rows
                                 if p.eligible_token_count > 0 and not contexts[p.page_id][3]}
                batch_picks = mobo_allocation.allocate(
                    self, conn, config, publish_times, candidate_snapshots, caption_snapshot,
                    profile_snapshot, profile_identity, now, quota=quota)
            for page in page_rows:
                language, task_publish_at, original_due, pre_reason = (
                    contexts[page.page_id] if paid_priority or balance_pool or coverage else page_context(page))
                material, selection, dw_wait = None, {}, None
                if paid_priority or balance_pool:
                    pick = batch_picks.get(page.page_id)
                    if pick is not None:
                        material, selection, pre_reason = pick.material, pick.selection, pick.reason
                elif page.eligible_token_count > 0 and not pre_reason:
                    excluded=self._cooldown_material_ids(conn,page.page_id,int(config['cooldown_days']))
                    if candidate_limit<5000 and len(excluded)>candidate_limit-50:
                        raise StoreError('fb_auto_candidate_reservations_changed','Page素材占用在计划期间变化，请重试',409)
                    blocked_content = set() if coverage else cooldown_content_ids(conn, page.page_id, task_publish_at, int(config.get("drama_cooldown_hours", 0)), now)
                    allowed = set(hit_drama['page_content_ids'].get(page.page_id, [])) if hit_drama and hit_drama.get('match_policy') else (set(target_content_ids(hit_drama, language)) if hit_drama else None)
                    page_snapshot = candidate_snapshots[page.page_id]
                    decision = Decision(page.page_id, profile_identity, profile_snapshot)
                    full = set() if hit_drama else drama_limit.full(conn, page.page_id, config)
                    candidate_pool = drama_limit.page_candidates(page_snapshot, full)
                    if not candidate_pool and page_snapshot.candidates and all(
                            m.content_id in full for m in page_snapshot.candidates):
                        pre_reason = drama_limit.EXHAUSTED
                    if not coverage and (not hit_drama or submitted_pool) and (decision.reason or page_snapshot.profile_error or not profile_supported):
                        candidate_pool = diverse_candidates(candidate_pool, candidate_limit, per_drama)
                    scoped_candidates = [item for item in candidate_pool if (allowed is None or item.content_id in allowed)
                        and page_caption.material_eligible(config,page.page_id,item,caption_snapshot)]
                    if submitted_pool:
                        from features.publish_candidate_pool import allows
                        scoped_candidates = [item for item in scoped_candidates if allows(submitted_pool, item.content_id, language, hit_drama.get("catalog", "dramawave"), item.material_id)]
                    candidates = [item for item in scoped_candidates if item.content_id not in blocked_content]
                    available = [item for item in candidates if item.material_id not in quota.full] if quota.full else candidates
                    if coverage:
                        available, dw_wait, pre_reason = coverage.choose(
                            page.page_id, language, task_publish_at, available, excluded, full)
                        # Coverage has already checked actual release time,
                        # daily capacity, held slots and per-Page exclusions.
                        eligible_count = len(available)
                        available = pool_balance.least_used(available, quota.counts)
                    if hit_drama and not submitted_pool:
                        material, selection = choose_material(available, excluded, materials=materials, config=config, page_id=page.page_id, slot_key=slot_key, scores=effect_scores)
                    else:
                        material, selection = choose_profile_material(available, excluded,
                            decision=decision, snapshot=page_snapshot, candidate_limit=candidate_limit,
                            materials=materials, config=config, page_id=page.page_id, slot_key=slot_key, scores=effect_scores)
                        if coverage and material is not None:
                            selection['material_allocation'] = pool_balance.evidence(
                                material.material_id, quota, 'prelaunch', eligible_count)
                    if material is None and scoped_candidates and not pre_reason and not dw_wait:
                        if not candidates:
                            pre_reason = "fb_auto_no_video_after_drama_cooldown"
                        elif all(item.material_id in excluded for item in candidates):
                            pre_reason = "fb_auto_no_video_after_material_cooldown"
                        elif quota.full and all(item.material_id in excluded for item in available):
                            pre_reason = mobo_allocation.EXHAUSTED
                if material is not None and (not hit_drama or submitted_pool) and material.deploy_time > int(now_dt.timestamp()):
                    from features.drama_launch_window import release_timing
                    selection["hit_publish_timing"] = release_timing(material.deploy_time, now_dt)
                    task_publish_at = selection["hit_publish_timing"]["publish_at_utc"]
                if material is not None and hit_drama and hit_drama.get('timing_policy'):
                    from features.hit_publish import timing, POLICY
                    if hit_drama['timing_policy'] == POLICY:
                        selection['hit_publish_timing'] = timing(hit_drama['release_times'], material.content_id, language, now_dt)
                        task_publish_at = selection['hit_publish_timing']['publish_at_utc']
                reason = pre_reason or ("" if page.eligible_token_count > 0 else "fb_page_missing_eligible_token")
                snapshot_status = "eligible" if not reason else "skipped"
                if upcoming_claim:
                    conn.execute("UPDATE fb_auto_run_page SET snapshot_status=?,skip_reason=?,eligible_token_count=? WHERE run_id=? AND page_id=?",
                                 (snapshot_status,reason,page.eligible_token_count,run_id,page.page_id))
                else:
                    conn.execute("INSERT INTO fb_auto_run_page(run_id,page_id,group_id,group_ids_json,owner_user_id,timezone,language,eligible_token_count,snapshot_status,skip_reason) VALUES(?,?,?,?,?,?,?,?,?,?)", (run_id, page.page_id, page.group_id, json.dumps(list(page.group_ids)), page.owner_user_id, page.timezone, language, page.eligible_token_count, snapshot_status, reason))
                if dw_wait:
                    upcoming.wait(conn,run_id,page.page_id,original_due,dw_wait)
                    waiting += 1
                    continue
                review = page_reviews.get(language)
                future_alternatives = (review is not None and review.pending and reason in
                                       {'fb_auto_no_video_after_drama_cooldown','fb_auto_no_video_after_material_cooldown',
                                        mobo_allocation.EXHAUSTED, drama_limit.EXHAUSTED})
                if (material is None and review is not None and review.retry_at is not None and
                        (not reason or reason == 'fb_auto_no_eligible_video' or future_alternatives)):
                    upcoming.wait(conn,run_id,page.page_id,original_due,review)
                    waiting += 1
                    continue
                if upcoming_claim:
                    conn.execute('DELETE FROM fb_auto_mobo_wait WHERE run_id=? AND page_id=?',(run_id,page.page_id))
                if material is not None and getattr(material, 'social_effect', None):
                    selection['social_effect'] = material.social_effect
                status = "planned"
                if reason:
                    status = "skipped"
                elif material is None:
                    status, reason = "skipped", "fb_auto_no_eligible_video"
                gpu_job_id = "fb-page-" + __import__("hashlib").sha256(f"{template_id}:{template['current_version']}:{slot_key}:{page.page_id}".encode()).hexdigest()[:48]
                values = (run_id, template_id, int(template["current_version"]), page.page_id, page.group_id, status, reason, material.material_id if material else "", material.content_id if material else "", "", self._message(config, material) if material else "", now, now if status == "skipped" else "", task_publish_at, str(config["video_template"]), gpu_job_id, material.media_url if material else "")
                try:
                    task_cursor = conn.execute("INSERT INTO fb_auto_task(run_id,template_id,template_version,page_id,group_id,status,skip_reason,material_id,content_id,media_url,message_text,created_at_utc,completed_at_utc,planned_publish_at_utc,video_template,gpu_job_id,source_media_url) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", values)
                except sqlite3.IntegrityError:
                    status, reason = "skipped", "fb_auto_page_task_conflict"
                    values = (run_id, template_id, int(template["current_version"]), page.page_id, page.group_id, status, reason, material.material_id if material else "", material.content_id if material else "", "", self._message(config, material) if material else "", now, now, task_publish_at, str(config["video_template"]), gpu_job_id, material.media_url if material else "")
                    task_cursor = conn.execute("INSERT INTO fb_auto_task(run_id,template_id,template_version,page_id,group_id,status,skip_reason,material_id,content_id,media_url,message_text,created_at_utc,completed_at_utc,planned_publish_at_utc,video_template,gpu_job_id,source_media_url) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", values)
                if status == "planned" and material is not None and "{{url}}" in str(config["message_template"]) and not moboreels_fb.contains(config["message_template"]):
                    task_id = int(task_cursor.lastrowid)
                    selection['caption']=page_caption.freeze(self,conn,config,page,material,task_id,link_timestamp,caption_snapshot)
                if status == 'planned' and material is not None and page_caption.handles(config) and '{{url}}' not in config['message_template']:
                    selection['caption']=page_caption.freeze(self,conn,config,page,material,int(task_cursor.lastrowid),link_timestamp,caption_snapshot)
                if status == "planned" and material is not None and moboreels_fb.contains(config["message_template"]):
                    from .moboreels import intent
                    conn.execute("UPDATE fb_auto_task SET moboreels_json=? WHERE id=?", (json.dumps(intent(config,material,dict(template)),ensure_ascii=False),int(task_cursor.lastrowid)))
                if target_slot:
                    conn.execute("UPDATE fb_auto_task SET schedule_policy=? WHERE id=?", (target_daily.POLICY, int(task_cursor.lastrowid)))
                    target_daily.bind_slot(conn, target_schedule.source_key(template_id), day, page.page_id, ordinal, "fb_auto_task", int(task_cursor.lastrowid))
                if hit_drama:
                    if hit_drama.get('match_policy'):
                        from .hit_profile import profileaudit
                        selection['tag_profile'] = profileaudit(page.page_id, material.content_id, hit_drama) if material else {
                            'page_id': page.page_id, 'match_policy': hit_drama['match_policy'],
                            'selection_mode': 'strict_profile_match', 'selected_content_id': '',
                            'fallback': True, 'fallback_reason': reason or 'no_eligible_material'}
                        selection['tag_profile'].update(selected_content_id=material.content_id if material else '',
                                                        selected_material_id=material.material_id if material else '')
                        selection['hit_drama_publish'] = {key: value for key, value in hit_drama.items()
                            if key not in ('profiles', 'page_ids', 'page_languages', 'page_content_ids', 'skipped_pages')}
                        selection['hit_drama_publish']['matched_page_id'] = page.page_id
                        selection['hit_drama_publish']['allowed_content_ids'] = hit_drama['page_content_ids'].get(page.page_id, [])
                    else:
                        selection['hit_drama_publish'] = dict(hit_drama)
                try:
                    from features.story_copy.bridge import fb_plan
                    if status == 'planned' and material is not None:
                        fb_plan(selection,self,config,page,material,int(task_cursor.lastrowid),link_timestamp)
                except Exception as story_error:
                    __import__('logging').getLogger(__name__).warning('story_copy.fallback %s',type(story_error).__name__)
                conn.execute("UPDATE fb_auto_task SET selection_json=? WHERE id=?", (json.dumps(selection, sort_keys=True), int(task_cursor.lastrowid)))
                if status == "planned":
                    if coverage:
                        coverage.done.add(material.content_id)
                    quota.record(material.material_id)
                    ready_original(conn, task_cursor.lastrowid, config["video_template"], now)
                    queued += 1
                else: skipped += 1
            if upcoming_claim:
                conn.execute('UPDATE fb_auto_run SET queued_tasks=queued_tasks+?,skipped_tasks=skipped_tasks+? WHERE id=?',
                             (queued,skipped,run_id))
                self._refresh_run(conn,run_id,now)
            else:
                run_status = "queued" if queued or waiting else "completed"
                conn.execute("UPDATE fb_auto_run SET status=?,queued_tasks=?,skipped_tasks=?,completed_at_utc=? WHERE id=?", (run_status, queued, skipped, now if run_status == "completed" else "", run_id))
            conn.commit()
        wait_counts = ({"waiting_release": waiting} if dw_plan is not None else
                       {"waiting_mobo": waiting} if mobo_plan is not None else {})
        return {"ok": True, "run_id": run_id, "idempotent": False, "summary": {"total_pages": total, "publishable_pages": publishable, "missing_token_pages": missing, "overlap_pages": sum(len(page.group_ids) > 1 for page in page_rows), "queued_tasks": queued, "skipped_tasks": skipped, **wait_counts}}

    def _late_cutoff(self, max_late_seconds: int | None = None) -> str:
        seconds = self.max_late_seconds if max_late_seconds is None else int(max_late_seconds)
        if not 0 <= seconds <= 86400:
            raise StoreError("fb_auto_max_late_invalid", "自动发布最大迟到宽限配置无效", 500)
        return utc_iso(self.now_fn() - timedelta(seconds=seconds))

    def _expire_late_auto_work(self, conn: sqlite3.Connection, now: str, cutoff: str) -> None:
        conn.execute(
            "UPDATE fb_auto_due_slot SET status='missed',error_code='fb_auto_due_slot_template_changed',lease_owner='',lease_expires_at_utc='',updated_at_utc=? WHERE schedule_policy<>'target_midnight_v1' AND trigger_type='auto' AND status='pending' AND NOT EXISTS (SELECT 1 FROM fb_auto_template t WHERE t.id=fb_auto_due_slot.template_id AND (t.current_version=fb_auto_due_slot.template_version OR fb_auto_due_slot.schedule_policy='target_midnight_v1'))",
            (now,),
        )
        conn.execute(
            "UPDATE fb_auto_due_slot SET status='missed',error_code='fb_auto_due_slot_too_late',lease_owner='',lease_expires_at_utc='',updated_at_utc=? WHERE schedule_policy<>'target_midnight_v1' AND trigger_type='auto' AND status IN ('pending','preparing') AND (status<>'preparing' OR (lease_expires_at_utc<>'' AND lease_expires_at_utc<?)) AND planned_publish_at_utc<?",
            (now, now, cutoff),
        )
        stale_runs = [
            int(item[0])
            for item in conn.execute(
                "SELECT DISTINCT x.run_id FROM fb_auto_task x JOIN fb_auto_run r ON r.id=x.run_id JOIN fb_auto_template t ON t.id=x.template_id WHERE NOT EXISTS(SELECT 1 FROM pipeline_canonical_hold h WHERE h.source_key='fb:auto:'||x.id) AND (x.status IN ('planned','ready') OR (x.status='preparing' AND x.lease_expires_at_utc<>'' AND x.lease_expires_at_utc<?)) AND x.schedule_policy<>'target_midnight_v1' AND r.trigger_type='auto' AND x.planned_publish_at_utc<? AND x.recovery_until_utc<=?",
                (now, cutoff, now),
            )
        ]
        conn.execute(
            "UPDATE fb_auto_task SET status='skipped',skip_reason='fb_auto_task_too_late',error_code='fb_auto_task_too_late',error_message='自动发布已超过最大迟到宽限，不再制作或发布',lease_owner='',lease_expires_at_utc='',next_prepare_at_utc='',completed_at_utc=? WHERE id IN (SELECT x.id FROM fb_auto_task x JOIN fb_auto_run r ON r.id=x.run_id WHERE NOT EXISTS(SELECT 1 FROM pipeline_canonical_hold h WHERE h.source_key='fb:auto:'||x.id) AND r.trigger_type='auto' AND (x.status IN ('planned','ready') OR (x.status='preparing' AND x.lease_expires_at_utc<>'' AND x.lease_expires_at_utc<?)) AND x.schedule_policy<>'target_midnight_v1' AND x.planned_publish_at_utc<? AND x.recovery_until_utc<=?)",
            (now, now, cutoff, now),
        )
        for run_id in stale_runs:
            self._refresh_run(conn, run_id, now)

    def claim_prepare_next(self, worker_id: str, lease_seconds: int = 3600, *, max_late_seconds: int | None = None, task_id=None) -> Optional[Dict[str, Any]]:
        now_dt, now = self.now_fn(), utc_iso(self.now_fn())
        lease = utc_iso(now_dt + timedelta(seconds=lease_seconds))
        cutoff = self._late_cutoff(max_late_seconds)
        with self._lock, self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            if task_id is None:
                self._expire_late_auto_work(conn, now, cutoff)
            row = conn.execute(
                f"SELECT x.* FROM fb_auto_task x JOIN fb_auto_template t ON t.id=x.template_id AND {explicit_publish.task_status_sql(task='x')} JOIN fb_auto_run r ON r.id=x.run_id WHERE NOT EXISTS(SELECT 1 FROM pipeline_canonical_hold h WHERE h.source_key='fb:auto:'||x.id) AND (((x.status='planned' AND (x.next_prepare_at_utc='' OR x.next_prepare_at_utc<=?)) OR (x.status='preparing' AND x.lease_expires_at_utc<?))) AND (x.schedule_policy='target_midnight_v1' OR r.trigger_type='manual' OR x.planned_publish_at_utc>=? OR x.recovery_until_utc>?) AND (? IS NULL OR x.id=?) ORDER BY x.planned_publish_at_utc,x.id LIMIT 1",
                (now, now, cutoff, now, task_id, task_id),
            ).fetchone()
            if row is None:
                conn.commit(); return None
            if task_id is None and not prepare_available(conn, now, "auto", row["planned_publish_at_utc"]):
                conn.commit(); return None
            conn.execute("UPDATE fb_auto_task SET status='preparing',lease_owner=?,lease_expires_at_utc=?,attempt_count=attempt_count+1,started_at_utc=CASE WHEN started_at_utc='' THEN ? ELSE started_at_utc END WHERE id=?", (worker_id, lease, now, int(row["id"])))
            conn.commit(); return dict(conn.execute("SELECT * FROM fb_auto_task WHERE id=?", (int(row["id"]),)).fetchone())

    def complete_prepare(self, task_id: int, prepared: Mapping[str, Any], *, max_late_seconds: int | None = None) -> Dict[str, Any]:
        now = utc_iso(self.now_fn())
        cutoff = self._late_cutoff(max_late_seconds)
        with self._lock, self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT x.*,r.trigger_type FROM fb_auto_task x JOIN fb_auto_run r ON r.id=x.run_id WHERE x.id=?", (task_id,)).fetchone()
            if row is None:
                raise StoreError("fb_auto_prepare_not_claimed", "视频制作任务未被领取", 409)
            if row["status"] == "skipped" and row["trigger_type"] == "manual" and row["skip_reason"] == "fb_auto_manual_template_disabled":
                conn.execute("UPDATE fb_auto_task SET prepared_at_utc=CASE WHEN prepared_at_utc='' THEN ? ELSE prepared_at_utc END WHERE id=?", (now, task_id))
                conn.commit()
                return {"ok": True, "task_id": task_id, "status": "skipped", "skip_reason": "fb_auto_manual_template_disabled"}
            if row["status"] != "preparing":
                raise StoreError("fb_auto_prepare_not_claimed", "视频制作任务未被领取", 409)
            template = conn.execute("SELECT status,current_version FROM fb_auto_template WHERE id=?", (int(row["template_id"]),)).fetchone()
            template_missing = template is None or template["status"] == "deleted"
            manual_disabled = row["trigger_type"] == "manual" and not explicit_publish.allows_task(conn, template, row)
            too_late = row["schedule_policy"] != target_daily.POLICY and row["trigger_type"] == "auto" and str(row["planned_publish_at_utc"]) < cutoff and str(row["recovery_until_utc"]) <= now
            if manual_disabled or template_missing or too_late:
                reason = "fb_auto_manual_template_disabled" if manual_disabled else ("fb_auto_template_deleted" if template_missing else "fb_auto_task_too_late")
                message = "视频制作期间模板已停用，手动任务不再发布" if manual_disabled else ("模板已删除，任务不再发布" if template_missing else "视频制作完成时已超过最大迟到宽限，不再发布")
                conn.execute(
                    "UPDATE fb_auto_task SET status='skipped',skip_reason=?,error_code=?,error_message=?,prepared_at_utc=?,lease_owner='',lease_expires_at_utc='',next_prepare_at_utc='',completed_at_utc=? WHERE id=?",
                    (reason, reason, message, now, now, task_id),
                )
                self._refresh_run(conn, int(row["run_id"]), now)
                conn.commit()
                return {"ok": True, "task_id": task_id, "status": "skipped", "skip_reason": reason}
            url = str(prepared.get("media_url") or "")
            if not url or url == row["source_media_url"]:
                raise StoreError("fb_auto_prepared_response_invalid", "视频制作结果无效", 502)
            conn.execute("UPDATE fb_auto_task SET status='ready',media_url=?,prepared_media_url=?,prepared_sha256=?,prepared_size_bytes=?,prepared_duration_seconds=?,prepared_profile=?,prepared_at_utc=?,lease_owner='',lease_expires_at_utc='',next_prepare_at_utc='',error_code='',error_message='' WHERE id=?", (url, url, str(prepared.get("sha256") or ""), int(prepared.get("size_bytes") or 0), str(prepared.get("duration_seconds") or ""), str(prepared.get("profile") or ""), now, task_id))
            self._refresh_run(conn, int(row["run_id"]), now)
            conn.commit()
        return {"ok": True, "task_id": task_id, "status": "ready"}

    def fail_prepare(self, task_id: int, code: str, message: str) -> Dict[str, Any]:
        now = utc_iso(self.now_fn())
        with self._lock, self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT x.*,r.trigger_type FROM fb_auto_task x JOIN fb_auto_run r ON r.id=x.run_id WHERE x.id=?", (task_id,)).fetchone()
            if row is not None and row["status"] == "skipped" and row["trigger_type"] == "manual" and row["skip_reason"] == "fb_auto_manual_template_disabled":
                conn.commit()
                return {"ok": True, "task_id": task_id, "status": "skipped", "skip_reason": "fb_auto_manual_template_disabled"}
            if row is None or row["status"] != "preparing":
                raise StoreError("fb_auto_prepare_not_claimed", "视频制作任务未被领取", 409)
            conn.execute("UPDATE fb_auto_task SET status='failed',error_code=?,error_message=?,lease_owner='',lease_expires_at_utc='',next_prepare_at_utc='',completed_at_utc=? WHERE id=?", (str(code)[:96], str(message)[:500], now, task_id))
            self._refresh_run(conn, int(row["run_id"]), now); conn.commit()
        return {"ok": True, "task_id": task_id, "status": "failed"}

    def defer_prepare(self, task_id: int, code: str, message: str, *, delay_seconds: int = 300) -> Dict[str, Any]:
        next_at = utc_iso(self.now_fn() + timedelta(seconds=max(300, min(int(delay_seconds), 3600))))
        with self._lock, self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT x.*,r.trigger_type FROM fb_auto_task x JOIN fb_auto_run r ON r.id=x.run_id WHERE x.id=?", (task_id,)).fetchone()
            if row is not None and row["status"] == "skipped" and row["trigger_type"] == "manual" and row["skip_reason"] == "fb_auto_manual_template_disabled":
                conn.commit()
                return {"ok": True, "task_id": task_id, "status": "skipped", "skip_reason": "fb_auto_manual_template_disabled"}
            if row is None or row["status"] != "preparing": raise StoreError("fb_auto_prepare_not_claimed", "视频制作任务未被领取", 409)
            template = conn.execute("SELECT status,current_version FROM fb_auto_template WHERE id=?", (int(row["template_id"]),)).fetchone()
            manual_disabled = row["trigger_type"] == "manual" and not explicit_publish.allows_task(conn, template, row)
            if manual_disabled or template is None or template["status"] == "deleted":
                now = utc_iso(self.now_fn())
                reason = "fb_auto_manual_template_disabled" if manual_disabled else "fb_auto_template_deleted"
                message = "视频制作重试前模板已停用，手动任务不再制作或发布" if manual_disabled else "模板已删除，任务不再制作或发布"
                conn.execute(
                    "UPDATE fb_auto_task SET status='skipped',skip_reason=?,error_code=?,error_message=?,lease_owner='',lease_expires_at_utc='',next_prepare_at_utc='',completed_at_utc=? WHERE id=?",
                    (reason, reason, message, now, task_id),
                )
                self._refresh_run(conn, int(row["run_id"]), now)
                conn.commit()
                return {"ok": True, "task_id": task_id, "status": "skipped", "skip_reason": reason}
            conn.execute("UPDATE fb_auto_task SET status='planned',error_code=?,error_message=?,lease_owner='',lease_expires_at_utc='',next_prepare_at_utc=? WHERE id=?", (str(code)[:96], str(message)[:500], next_at, task_id))
            self._refresh_run(conn, int(row["run_id"]), utc_iso(self.now_fn())); conn.commit()
        return {"ok": True, "task_id": task_id, "status": "planned", "deferred": True, "next_prepare_at_utc": next_at}

    def claim_next(self, worker_id: str, lease_seconds: int = 1200, *, max_late_seconds: int | None = None, task_id=None) -> Optional[Dict[str, Any]]:
        from .manual_batch import BatchError, task_policy
        now_dt, now = self.now_fn(), utc_iso(self.now_fn())
        lease = utc_iso(now_dt + timedelta(seconds=lease_seconds))
        cutoff = self._late_cutoff(max_late_seconds)
        with self._lock, self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            if task_id is None:
                self._expire_late_auto_work(conn, now, cutoff)
            invalid_runs = [
                int(item[0])
                for item in conn.execute(
                    f"SELECT DISTINCT run_id FROM fb_auto_task WHERE NOT EXISTS(SELECT 1 FROM pipeline_canonical_hold h WHERE h.source_key='fb:auto:'||fb_auto_task.id) AND (? IS NULL OR id=?) AND status='ready' AND NOT {ready_media_sql()}", (task_id, task_id)
                )
            ]
            conn.execute(
                f"UPDATE fb_auto_task SET status='skipped',skip_reason='fb_auto_prepared_contract_invalid',error_code='fb_auto_prepared_contract_invalid',error_message='成片审计契约不完整，已安全终止且不会发布',lease_owner='',lease_expires_at_utc='',completed_at_utc=? WHERE NOT EXISTS(SELECT 1 FROM pipeline_canonical_hold h WHERE h.source_key='fb:auto:'||fb_auto_task.id) AND (? IS NULL OR id=?) AND status='ready' AND NOT {ready_media_sql()}",
                (now, task_id, task_id),
            )
            for run_id in invalid_runs:
                self._refresh_run(conn, run_id, now)
            # Future planning uses reservations; recheck actual publication
            # timestamps at execution in case yesterday's task published late.
            due = conn.execute("""SELECT x.*,v.config_json
                FROM fb_auto_task x JOIN fb_auto_template_version v
                ON v.template_id=x.template_id AND v.version=x.template_version
                WHERE NOT EXISTS(SELECT 1 FROM pipeline_canonical_hold h WHERE h.source_key='fb:auto:'||x.id) AND x.status='ready' AND x.planned_publish_at_utc<=? AND (? IS NULL OR x.id=?) ORDER BY x.id LIMIT 1000""", (now, task_id, task_id)).fetchall()
            for candidate in due:
                # Manual reservations live in this same SQLite transaction domain.
                # Keep existing auto tasks frozen while a manual Page hold exists.
                if (manual_block(conn, candidate["page_id"], candidate["material_id"], execution=True)
                        or automatic_block(conn, candidate["page_id"], candidate["material_id"], execution=True, exclude_task=candidate["id"])):
                    continue
                try:
                    policy = task_policy(conn, candidate)
                except (BatchError, ValueError, KeyError, TypeError, IndexError):
                    conn.execute("UPDATE fb_auto_task SET status='skipped',skip_reason='fb_manual_batch_invalid',error_code='fb_manual_batch_invalid',completed_at_utc=? WHERE id=? AND status='ready'", (now, candidate['id']))
                    self._refresh_run(conn, int(candidate['run_id']), now)
                    continue
                if policy:
                    cooldown_days = int(_loads(candidate['config_json'], {}).get('cooldown_days', 14))
                    # UI exact-material runs preserve the configured creation-time
                    # cooldown; the older operator CLI retains its existing policy.
                    history_check = (("created_at_utc>=?" if cooldown_days > 0 else "0 AND created_at_utc>=?") if policy.get('material_cooldown_basis') == 'created_at'
                                     else "COALESCE(NULLIF(completed_at_utc,''),created_at_utc)>?")
                    conflict = conn.execute(f"""SELECT 1 FROM fb_auto_task WHERE page_id=? AND material_id=? AND id<>?
                        AND (status IN ('planned','preparing','ready','running','submitted','unknown') OR
                        (status IN ('published','failed_without_retry') AND {history_check})) LIMIT 1""",
                        (candidate['page_id'], candidate['material_id'], candidate['id'], utc_iso(now_dt-timedelta(days=cooldown_days)))).fetchone()
                    unknown = conn.execute("SELECT 1 FROM fb_auto_task WHERE page_id=? AND material_id=? AND id<>? AND (status='unknown' OR unknown_outcome=1) LIMIT 1",
                        (candidate['page_id'], candidate['material_id'], candidate['id'])).fetchone()
                    if not unknown and policy.get('material_cooldown_basis') == 'created_at':
                        unknown = conn.execute("SELECT 1 FROM fb_auto_publish_ledger WHERE page_id=? AND material_id=? AND task_id<>? AND (status='unknown' OR unknown_outcome=1) LIMIT 1",
                            (candidate['page_id'], candidate['material_id'], candidate['id'])).fetchone()
                    if conflict or unknown:
                        reason = 'fb_auto_page_unknown_at_publish' if unknown else 'fb_auto_material_cooldown_at_publish'
                        conn.execute("UPDATE fb_auto_task SET status='skipped',skip_reason=?,error_code=?,completed_at_utc=? WHERE id=? AND status='ready'", (reason, reason, now, candidate['id']))
                        self._refresh_run(conn, int(candidate['run_id']), now)
                        continue
                    if policy['waive_drama_cooldown']:
                        continue
                hours = int(_loads(candidate['config_json'], {}).get('drama_cooldown_hours', 0))
                if not hours:
                    continue
                recent = conn.execute("""SELECT 1 FROM fb_auto_task WHERE page_id=? AND content_id=?
                    AND id<>? AND status IN ('published','failed_without_retry')
                    AND COALESCE(NULLIF(completed_at_utc,''),created_at_utc)>? LIMIT 1""",
                    (candidate['page_id'],candidate['content_id'],candidate['id'],utc_iso(now_dt-timedelta(hours=hours)))).fetchone()
                if recent:
                    conn.execute("UPDATE fb_auto_task SET status='skipped',skip_reason='fb_auto_drama_cooldown_at_publish',error_code='fb_auto_drama_cooldown_at_publish',completed_at_utc=? WHERE id=? AND status='ready'", (now,candidate['id']))
                    self._refresh_run(conn, int(candidate['run_id']), now)
            rows = conn.execute(f"SELECT x.* FROM fb_auto_task x JOIN fb_auto_template t ON t.id=x.template_id AND {explicit_publish.task_status_sql(task='x')} WHERE NOT EXISTS(SELECT 1 FROM pipeline_canonical_hold h WHERE h.source_key='fb:auto:'||x.id) AND x.status='ready' AND (x.schedule_policy='target_midnight_v1' OR x.recovery_until_utc='' OR x.recovery_until_utc>?) AND x.unknown_outcome=0 AND {ready_media_sql('x.')} AND x.planned_publish_at_utc<=? AND NOT EXISTS (SELECT 1 FROM fb_auto_task other WHERE other.page_id=x.page_id AND other.id<>x.id AND other.status='running') AND (? IS NULL OR x.id=?) ORDER BY x.planned_publish_at_utc,x.id LIMIT 1000", (now, now, task_id, task_id)).fetchall()
            row = None
            for candidate in rows:
                if (manual_block(conn, candidate["page_id"], candidate["material_id"], execution=True)
                        or automatic_block(conn, candidate["page_id"], candidate["material_id"], execution=True, exclude_task=candidate["id"])):
                    continue
                try:
                    policy = task_policy(conn, candidate)
                except (BatchError, ValueError, KeyError, TypeError, IndexError):
                    conn.execute("UPDATE fb_auto_task SET status='skipped',skip_reason='fb_manual_batch_invalid',error_code='fb_manual_batch_invalid',completed_at_utc=? WHERE id=? AND status='ready'", (now, candidate['id']))
                    self._refresh_run(conn, int(candidate['run_id']), now)
                    continue
                row = candidate
                break
            if row is None:
                conn.commit(); return None
            updated = conn.execute(f"UPDATE fb_auto_task SET status='running',lease_owner=?,lease_expires_at_utc=?,attempt_count=attempt_count+1,started_at_utc=CASE WHEN started_at_utc='' THEN ? ELSE started_at_utc END WHERE id=? AND status='ready' AND unknown_outcome=0 AND {ready_media_sql()} AND planned_publish_at_utc<=? AND EXISTS (SELECT 1 FROM fb_auto_template t WHERE t.id=fb_auto_task.template_id AND {explicit_publish.task_status_sql(task='fb_auto_task')}) AND NOT EXISTS (SELECT 1 FROM fb_auto_task x WHERE x.page_id=fb_auto_task.page_id AND x.id<>fb_auto_task.id AND x.status='running')", (worker_id, lease, now, int(row["id"]), now)).rowcount
            if updated != 1:
                conn.rollback(); return None
            conn.execute("UPDATE fb_auto_run SET status='running' WHERE id=?", (int(row["run_id"]),))
            try:
                from features.story_copy.bridge import fb_final, fb_redirect
                fb_final(conn,'fa',row,extra_link_writer=fb_redirect)
            except Exception as story_error:
                __import__('logging').getLogger(__name__).warning('story_copy.fallback %s',type(story_error).__name__)
            conn.commit()
            claimed = conn.execute("SELECT * FROM fb_auto_task WHERE id=?", (int(row["id"]),)).fetchone()
            return dict(claimed)

    def maintenance_tick(self) -> Dict[str, int]:
        """Settle expired native leases without reclaiming or replaying work."""
        now = utc_iso(self.now_fn())
        with self._lock, self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            rows = conn.execute("SELECT * FROM fb_auto_task WHERE status IN ('running','preparing') AND lease_expires_at_utc<>'' AND lease_expires_at_utc<?", (now,)).fetchall()
            from features.fb_video_publish.guards import has_table
            has_operations = has_table(conn, "pipeline_fb_operation")
            failed_preparing, unknown_count = 0, 0
            for row in rows:
                # Current dispatch renews this native lease immediately before
                # granting a Graph credential, with a 120-second POST timeout.
                # BEGIN IMMEDIATE serializes that renewal with this expiry read.
                evidence = bool(row["graph_post_id"] or row["unknown_outcome"] or conn.execute(
                    "SELECT 1 FROM fb_auto_publish_attempt WHERE task_id=? LIMIT 1", (row["id"],)).fetchone())
                if not evidence and has_operations:
                    evidence = bool(conn.execute("SELECT 1 FROM pipeline_fb_operation WHERE source_key=? AND stage='publish' LIMIT 1",
                                                 ("fb:auto:" + str(row["id"]),)).fetchone())
                if row["status"] == "preparing" and not evidence:
                    conn.execute("""UPDATE fb_auto_task SET status='failed',error_code='fb_auto_prepare_worker_interrupted',
                        error_message='视频准备执行已超时，未向平台发布',lease_owner='',lease_expires_at_utc='',
                        next_prepare_at_utc='',completed_at_utc=? WHERE id=?""", (now, row["id"]))
                    failed_preparing += 1
                    self._refresh_run(conn, int(row["run_id"]), now)
                    continue
                definite_attempts = int(conn.execute(
                    "SELECT COUNT(*) FROM fb_auto_publish_attempt WHERE task_id=? AND result_kind='definite_failure'",
                    (int(row["id"]),),
                ).fetchone()[0])
                conn.execute("UPDATE fb_auto_task SET status='unknown',unknown_outcome=1,error_code='fb_auto_worker_interrupted',error_message='发布执行中断，结果待人工确认',completed_at_utc=? WHERE id=?", (now, int(row["id"])))
                self._upsert_ledger(conn, int(row["id"]), row["page_id"], row["material_id"], "unknown", row["graph_post_id"], definite_attempts, True, "fb_auto_worker_interrupted", now)
                self._refresh_run(conn, int(row["run_id"]), now)
                unknown_count += 1
            conn.commit()
            return {"failed_preparing": failed_preparing, "unknown_marked": unknown_count}

    def mark_stale_running_unknown(self) -> int:
        return self.maintenance_tick()["unknown_marked"]

    def complete_task(self, task_id: int, outcome: Mapping[str, Any]) -> Dict[str, Any]:
        status = str(outcome.get("status") or "")
        if status not in {"submitted", "failed", "unknown"}:
            raise StoreError("invalid_request", "任务结果无效", 400)
        post_id = str(outcome.get("graph_post_id") or "")
        if status == "submitted" and not post_id:
            raise StoreError("fb_auto_graph_id_missing", "Graph成功响应缺少发布ID", 502)
        now = utc_iso(self.now_fn())
        with self._lock, self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM fb_auto_task WHERE id=?", (task_id,)).fetchone()
            if row is None or row["status"] != "running":
                raise StoreError("fb_auto_task_not_claimed", "任务未处于可完成状态", 409)
            code = str(outcome.get("error_code") or "")[:96]
            message = str(outcome.get("error_message") or "")[:500]
            unknown = status == "unknown"
            next_reconcile = utc_iso(self.now_fn() + timedelta(minutes=5)) if status == "submitted" else ""
            conn.execute("UPDATE fb_auto_task SET status=?,graph_post_id=?,error_code=?,error_message=?,unknown_outcome=?,lease_owner='',lease_expires_at_utc='',next_reconcile_at_utc=?,completed_at_utc=? WHERE id=?", (status, post_id, code, message, int(unknown), next_reconcile, now, task_id))
            self._upsert_ledger(conn, task_id, row["page_id"], row["material_id"], status, post_id, int(outcome.get("definite_attempts") or 0), unknown, code, now)
            self._refresh_run(conn, int(row["run_id"]), now)
            conn.commit()
        return {"ok": True, "task_id": task_id, "status": status, "graph_object_id": post_id, "unknown_outcome": unknown}

    def complete_submitted_with_attempt(self, task_id: int, sequence: int, *, credential_id: str, fb_user_id: str, graph_post_id: str, trace_id: str = "", definite_attempts: int = 0) -> Dict[str, Any]:
        """Atomically persist Meta acceptance, Graph ID, task and ledger."""
        post_id = str(graph_post_id or "")
        if not post_id:
            raise StoreError("fb_auto_graph_id_missing", "Graph成功响应缺少发布ID", 502)
        now, next_reconcile = utc_iso(self.now_fn()), utc_iso(self.now_fn() + timedelta(minutes=5))
        with self._lock, self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM fb_auto_task WHERE id=? AND status='running'", (task_id,)).fetchone()
            if row is None:
                raise StoreError("fb_auto_task_not_claimed", "任务未处于可完成状态", 409)
            conn.execute("INSERT INTO fb_auto_publish_attempt(task_id,sequence,credential_id,fb_user_id,result_kind,error_code,trace_id,created_at_utc) VALUES(?,?,?,?,?,'',?,?)", (task_id, int(sequence), str(credential_id)[:64], str(fb_user_id)[:64], "accepted", str(trace_id)[:128], now))
            conn.execute("UPDATE fb_auto_task SET status='submitted',graph_post_id=?,error_code='',error_message='',unknown_outcome=0,lease_owner='',lease_expires_at_utc='',next_reconcile_at_utc=?,completed_at_utc=? WHERE id=?", (post_id, next_reconcile, now, task_id))
            self._upsert_ledger(conn, task_id, row["page_id"], row["material_id"], "submitted", post_id, int(definite_attempts), False, "", now)
            self._refresh_run(conn, int(row["run_id"]), now)
            conn.commit()
        return {"ok": True, "task_id": task_id, "status": "submitted", "graph_object_id": post_id, "unknown_outcome": False, "next_reconcile_at_utc": next_reconcile}

    def record_attempt(self, task_id: int, sequence: int, *, credential_id: str, fb_user_id: str, result_kind: str, error_code: str = "", trace_id: str = "") -> None:
        if result_kind not in {"accepted", "definite_failure", "unknown"}:
            raise StoreError("invalid_request", "尝试结果无效", 400)
        with self.connect() as conn:
            conn.execute("INSERT INTO fb_auto_publish_attempt(task_id,sequence,credential_id,fb_user_id,result_kind,error_code,trace_id,created_at_utc) VALUES(?,?,?,?,?,?,?,?)", (task_id, sequence, str(credential_id)[:64], str(fb_user_id)[:64], result_kind, str(error_code)[:96], str(trace_id)[:128], utc_iso(self.now_fn())))

    def claim_submitted(self, worker_id: str, lease_seconds: int = 1200, *, task_id=None) -> Optional[Dict[str, Any]]:
        now_dt, now = self.now_fn(), utc_iso(self.now_fn())
        lease = utc_iso(now_dt + timedelta(seconds=lease_seconds))
        with self._lock, self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM fb_auto_task WHERE (status='submitted' OR (? IS NOT NULL AND status='unknown' AND TRIM(graph_post_id)<>'')) AND (next_reconcile_at_utc='' OR next_reconcile_at_utc<=?) AND (lease_expires_at_utc='' OR lease_expires_at_utc<?) AND (? IS NULL OR id=?) ORDER BY id LIMIT 1", (task_id, now, now, task_id, task_id)).fetchone()
            if row is None:
                conn.commit(); return None
            if conn.execute("UPDATE fb_auto_task SET status='submitted',lease_owner=?,lease_expires_at_utc=? WHERE id=? AND status=? AND (next_reconcile_at_utc='' OR next_reconcile_at_utc<=?) AND (lease_expires_at_utc='' OR lease_expires_at_utc<?)", (worker_id, lease, int(row["id"]), row["status"], now, now)).rowcount != 1:
                conn.rollback(); return None
            conn.commit(); return dict(conn.execute("SELECT * FROM fb_auto_task WHERE id=?", (int(row["id"]),)).fetchone())

    def reconcile_task(self, task_id: int, status: str, *, error_code: str = "", error_message: str = "") -> Dict[str, Any]:
        if status not in {"published", "failed_without_retry", "submitted", "unknown"}:
            raise StoreError("invalid_request", "对账状态无效", 400)
        now = utc_iso(self.now_fn())
        with self._lock, self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM fb_auto_task WHERE id=? AND status='submitted'", (task_id,)).fetchone()
            if row is None: raise StoreError("fb_auto_task_not_submitted", "任务不在待对账状态", 409)
            completed = "" if status == "submitted" else now
            unknown = status == "unknown" or (status == "submitted" and bool(row["unknown_outcome"]))
            next_reconcile = utc_iso(self.now_fn() + timedelta(minutes=5)) if status in {"submitted", "unknown"} and row["graph_post_id"] else ""
            conn.execute("UPDATE fb_auto_task SET status=?,error_code=?,error_message=?,unknown_outcome=?,lease_owner='',lease_expires_at_utc='',next_reconcile_at_utc=?,completed_at_utc=? WHERE id=?", (status, str(error_code)[:96], str(error_message)[:500], int(unknown), next_reconcile, completed, task_id))
            self._upsert_ledger(conn, task_id, row["page_id"], row["material_id"], status, row["graph_post_id"], 0, unknown, str(error_code)[:96], now)
            self._refresh_run(conn, int(row["run_id"]), now); conn.commit()
        return {"ok": True, "task_id": task_id, "status": status, "graph_object_id": row["graph_post_id"], "unknown_outcome": unknown, "next_reconcile_at_utc": next_reconcile}

    @staticmethod
    def _upsert_ledger(conn: sqlite3.Connection, task_id: int, page_id: str, material_id: str, status: str, post_id: str, attempts: int, unknown: bool, code: str, now: str) -> None:
        conn.execute("INSERT INTO fb_auto_publish_ledger(task_id,page_id,material_id,status,graph_post_id,definite_attempts,unknown_outcome,error_code,created_at_utc,updated_at_utc) VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(task_id) DO UPDATE SET status=excluded.status,graph_post_id=excluded.graph_post_id,definite_attempts=MAX(fb_auto_publish_ledger.definite_attempts,excluded.definite_attempts),unknown_outcome=excluded.unknown_outcome,error_code=excluded.error_code,updated_at_utc=excluded.updated_at_utc", (task_id, page_id, material_id, status, post_id, attempts, int(unknown), code, now, now))

    @staticmethod
    def _refresh_run(conn: sqlite3.Connection, run_id: int, now: str) -> None:
        counts = {row[0]: int(row[1]) for row in conn.execute("SELECT status,COUNT(*) FROM fb_auto_task WHERE run_id=? GROUP BY status", (run_id,))}
        if (any(counts.get(name) for name in ("planned", "preparing", "ready", "queued", "running"))
                or conn.execute('SELECT 1 FROM fb_auto_mobo_wait WHERE run_id=? LIMIT 1',(run_id,)).fetchone()):
            status, completed = "running", ""
        elif counts.get("unknown") or counts.get("submitted"):
            status, completed = "attention_required", now
        elif (counts.get("failed") or counts.get("failed_without_retry")) and (counts.get("published") or counts.get("skipped")):
            status, completed = "partial_failed", now
        elif counts.get("failed") or counts.get("failed_without_retry"):
            status, completed = "failed", now
        else:
            status, completed = "completed", now
        conn.execute("UPDATE fb_auto_run SET status=?,completed_at_utc=? WHERE id=?", (status, completed, run_id))

    def list_runs(self, actor: ActorScope, *, limit: int = 50, offset: int = 0) -> Dict[str, Any]:
        from .run_summary import annotate_runs
        clause, params = self._scope_clause(actor, "t")
        with self.connect() as conn:
            conn.execute("BEGIN")
            total = int(conn.execute(f"SELECT COUNT(*) FROM fb_auto_run r JOIN fb_auto_template t ON t.id=r.template_id WHERE 1=1{clause}", params).fetchone()[0])
            rows = conn.execute(f"""SELECT r.*,t.name,t.status template_status,
                    d.id AS manual_plan_id,d.created_at_utc AS submitted_at_utc
                FROM fb_auto_run r JOIN fb_auto_template t ON t.id=r.template_id
                LEFT JOIN fb_auto_due_slot d ON r.trigger_type='manual' AND d.trigger_type='manual'
                    AND d.template_id=r.template_id AND d.slot_key=r.slot_key
                WHERE 1=1{clause} ORDER BY r.id DESC LIMIT ? OFFSET ?""", params + (limit, offset)).fetchall()
            items = [dict(row) for row in rows]
            annotate_runs(conn, items, self.now_fn())
            # create_run commits before the planner fills in due_slot.run_id.
            # Match the unique slot key as well to avoid showing both records.
            unbatched = f"""FROM fb_auto_due_slot d JOIN fb_auto_template t ON t.id=d.template_id
                WHERE d.trigger_type='manual' AND d.run_id IS NULL {clause}
                AND NOT EXISTS (SELECT 1 FROM fb_auto_run r
                                WHERE r.template_id=d.template_id AND r.slot_key=d.slot_key)"""
            plan_total = conn.execute("SELECT COUNT(*) " + unbatched, params).fetchone()[0]
            plan_rows = conn.execute("""SELECT d.id AS manual_plan_id,d.template_id,d.template_version,
                t.name,d.trigger_type,d.status,d.error_code,d.created_at_utc,d.updated_at_utc,d.available_at_utc
                """ + unbatched + " ORDER BY d.id DESC LIMIT ? OFFSET ?", params + (limit, offset)).fetchall()
        for item in items:
            item.pop("config_json", None)
        return {"ok": True, "items": items, "total": total, "limit": limit, "offset": offset,
                "manual_plans": [dict(row) for row in plan_rows], "manual_plan_total": plan_total}

    def get_run(self, run_id: int, actor: ActorScope) -> Dict[str, Any]:
        from .run_summary import annotate_runs
        clause, params = self._scope_clause(actor, "t")
        with self.connect() as conn:
            conn.execute("BEGIN")
            run = conn.execute(f"SELECT r.*,t.name,t.status template_status FROM fb_auto_run r JOIN fb_auto_template t ON t.id=r.template_id WHERE r.id=?{clause}", (run_id,) + params).fetchone()
            if run is None:
                raise StoreError("fb_auto_run_not_found", "运行记录不存在", 404)
            run = dict(run)
            annotate_runs(conn, [run], self.now_fn())
            tasks = conn.execute("SELECT id,page_id,group_id,status,skip_reason,schedule_policy,selection_json,material_id,content_id,short_url,long_url,video_template,gpu_job_id,planned_publish_at_utc,prepared_profile,prepared_sha256,prepared_size_bytes,prepared_duration_seconds,prepared_at_utc,graph_post_id,error_code,error_message,unknown_outcome,created_at_utc,completed_at_utc FROM fb_auto_task WHERE run_id=? ORDER BY id", (run_id,)).fetchall()
            pages = conn.execute("SELECT page_id,group_id,group_ids_json,timezone,language,eligible_token_count,snapshot_status,skip_reason FROM fb_auto_run_page WHERE run_id=? ORDER BY page_id", (run_id,)).fetchall()
            waiting = conn.execute("""SELECT w.page_id,w.original_due,w.next_check,p.skip_reason
                FROM fb_auto_mobo_wait w JOIN fb_auto_run_page p ON p.run_id=w.run_id AND p.page_id=w.page_id
                WHERE w.run_id=? ORDER BY w.next_check,w.page_id""", (run_id,)).fetchall()
            plan = conn.execute('SELECT plan_json FROM fb_auto_mobo_plan WHERE run_id=?',(run_id,)).fetchone()
            attempts = conn.execute("SELECT a.task_id,a.sequence,a.credential_id,a.fb_user_id,a.result_kind,a.error_code,a.trace_id,a.created_at_utc FROM fb_auto_publish_attempt a JOIN fb_auto_task t ON t.id=a.task_id WHERE t.run_id=? ORDER BY a.task_id,a.sequence", (run_id,)).fetchall()
        result = {key: run[key] for key in run.keys() if key != "config_json"}
        result["config"] = _loads(run["config_json"], {})
        result["metric_generation_ids"] = _loads(result.pop("metric_generation_ids_json", "[]"), [])
        result["tasks"] = []
        for row in tasks:
            item = dict(row)
            item["graph_object_id"] = item.pop("graph_post_id")
            if item["schedule_policy"] == target_daily.POLICY:
                due = str(item["planned_publish_at_utc"]) <= utc_iso(self.now_fn())
                item["schedule_state"] = ("late_preparing" if due else "preparing") if item["status"] in {"planned", "preparing"} else ("ready_to_publish" if due else "waiting_publish") if item["status"] == "ready" else item["status"]
                item["prepare_at_utc"] = target_daily.utc_at(datetime.fromisoformat(item["planned_publish_at_utc"]).astimezone(BEIJING).date().isoformat())
            result["tasks"].append(item)
        result["page_snapshots"] = []
        for row in pages:
            item = dict(row)
            item["group_ids"] = _loads(item.pop("group_ids_json"), [])
            result["page_snapshots"].append(item)
        result["attempts"] = [dict(row) for row in attempts]
        if plan:
            discovered = json.loads(plan["plan_json"])
            if discovered.get("policy") == release_coverage.POLICY:
                result["release_coverage"] = release_coverage.summary(discovered, tasks, pages)
            else:
                result["mobo_discovery"] = upcoming.discovery_summary(discovered)
        if waiting:
            result["waiting_pages"] = [{"page_id": row["page_id"], "reason": row["skip_reason"],
                "original_planned_publish_at_utc": row["original_due"],
                "next_check_at_utc": utc_iso(datetime.fromtimestamp(row["next_check"], UTC))} for row in waiting]
        result["skipped_pages"] = [{"page_id": task["page_id"], "reason": task["skip_reason"] or task["error_code"]}
                                   for task in result["tasks"] if task["status"] == "skipped"]
        native_pages = {t["page_id"] for t in result["tasks"]}
        result["skipped_pages"].extend({"page_id": p["page_id"], "reason": p["skip_reason"]}
            for p in result["page_snapshots"] if p["snapshot_status"] == "skipped" and p["page_id"] not in native_pages)
        for skipped in result["skipped_pages"]:
            if skipped["reason"] == mobo_allocation.EXHAUSTED:
                skipped["message"] = mobo_allocation.EXHAUSTED_TEXT
            elif skipped["reason"] == drama_limit.EXHAUSTED:
                skipped["message"] = "该 Page 的候选剧目均已达到同剧 2 次上限"
        return {"ok": True, "run": result}

    @staticmethod
    def _activate_metric_generation(conn: sqlite3.Connection, *, platform: int, day: str, product: str, generation_id: int, refreshed_at_utc: str, activated_at_utc: str) -> bool:
        current = conn.execute("SELECT g.refreshed_at_utc FROM fb_auto_metric_active_pointer p JOIN fb_auto_metric_generation g ON g.id=p.generation_id WHERE p.platform=? AND p.metric_date=? AND p.product=?", (platform, day, product)).fetchone()
        try:
            candidate_time = datetime.fromisoformat(refreshed_at_utc).astimezone(UTC)
            current_time = datetime.fromisoformat(str(current[0])).astimezone(UTC) if current else None
        except (TypeError, ValueError):
            raise StoreError("fb_auto_metric_refresh_time_invalid", "指标刷新时间无效", 400) from None
        if current_time is not None and candidate_time < current_time:
            return False
        conn.execute("INSERT INTO fb_auto_metric_active_pointer(platform,metric_date,product,generation_id,activated_at_utc) VALUES(?,?,?,?,?) ON CONFLICT(platform,metric_date,product) DO UPDATE SET generation_id=excluded.generation_id,activated_at_utc=excluded.activated_at_utc", (platform, day, product, generation_id, activated_at_utc))
        return True

    def record_metric_generation(self, *, platform: int, metric_date: str, product: str, rows: Iterable[Mapping[str, Any]], refreshed_at_utc: str) -> Dict[str, Any]:
        """Publish an immutable complete day and atomically swing its active pointer."""
        from .metrics import checksum_rows, metric_date as clean_date, nonnegative_decimal
        day = clean_date(metric_date)
        if product != "Dramawave" or int(platform) != 0:
            raise StoreError("fb_auto_metric_product_unsupported", "指标产品映射未开放", 409)
        canonical = []
        seen = set()
        for raw in rows:
            content_id, material_id = str(raw.get("content_id") or "").strip(), str(raw.get("material_id") or "").strip()
            key = (content_id, material_id)
            if not content_id or not re.fullmatch(r"[1-9][0-9]*", material_id) or key in seen:
                raise StoreError("fb_auto_metric_row_invalid", "指标缓存行身份无效", 400)
            seen.add(key)
            canonical.append({"content_id": content_id, "material_id": material_id, "spend": format(nonnegative_decimal(raw.get("spend")), "f"), "af_revenue0": format(nonnegative_decimal(raw.get("af_revenue0")), "f")})
        canonical.sort(key=lambda item: (item["content_id"], int(item["material_id"])))
        checksum = checksum_rows(canonical)
        key_raw = json.dumps([int(platform), day, product, refreshed_at_utc], separators=(",", ":"))
        generation_key = "fb-auto-metric-v1-" + __import__("hashlib").sha256(key_raw.encode()).hexdigest()
        now = utc_iso(self.now_fn())
        with self._lock, self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            existing = conn.execute("SELECT * FROM fb_auto_metric_generation WHERE generation_key=?", (generation_key,)).fetchone()
            if existing:
                if existing["status"] != "ready" or existing["checksum"] != checksum:
                    raise StoreError("fb_auto_metric_generation_conflict", "指标代次冲突", 409)
                self._activate_metric_generation(conn, platform=platform, day=day, product=product, generation_id=int(existing["id"]), refreshed_at_utc=str(existing["refreshed_at_utc"]), activated_at_utc=now)
                conn.commit()
                return {"id": int(existing["id"]), "status": "ready", "row_count": int(existing["row_count"]), "checksum": checksum, "idempotent": True}
            cursor = conn.execute("INSERT INTO fb_auto_metric_generation(generation_key,platform,metric_date,product,status,row_count,checksum,refreshed_at_utc,created_at_utc) VALUES(?,?,?,?,'building',0,'',?,?)", (generation_key, platform, day, product, refreshed_at_utc, now))
            generation_id = int(cursor.lastrowid)
            conn.executemany("INSERT INTO fb_auto_metric_daily(generation_id,content_id,material_id,spend,af_revenue0) VALUES(?,?,?,?,?)", [(generation_id, item["content_id"], item["material_id"], item["spend"], item["af_revenue0"]) for item in canonical])
            stored = conn.execute("SELECT content_id,material_id,spend,af_revenue0 FROM fb_auto_metric_daily WHERE generation_id=? ORDER BY content_id,LENGTH(material_id),material_id", (generation_id,)).fetchall()
            stored_checksum = checksum_rows(stored)
            if stored_checksum != checksum or len(stored) != len(canonical):
                raise StoreError("fb_auto_metric_checksum_mismatch", "指标缓存完整性校验失败", 500)
            conn.execute("UPDATE fb_auto_metric_generation SET status='ready',row_count=?,checksum=?,ready_at_utc=? WHERE id=?", (len(canonical), checksum, now, generation_id))
            self._activate_metric_generation(conn, platform=platform, day=day, product=product, generation_id=generation_id, refreshed_at_utc=refreshed_at_utc, activated_at_utc=now)
            conn.commit()
        return {"id": generation_id, "status": "ready", "row_count": len(canonical), "checksum": checksum, "idempotent": False}

    def record_metric_generation_streaming(self, *, platform: int, metric_date: str, product: str, rows: Iterable[Mapping[str, Any]], refreshed_at_utc: str) -> Dict[str, Any]:
        """Bounded-memory variant for the ordered server-side daily cursor."""
        from .metrics import metric_date as clean_date, nonnegative_decimal
        import hashlib
        day = clean_date(metric_date)
        if product != "Dramawave" or int(platform) != 0:
            raise StoreError("fb_auto_metric_product_unsupported", "指标产品映射未开放", 409)
        identity = json.dumps([platform, day, product, refreshed_at_utc], separators=(",", ":"))
        generation_key = "fb-auto-metric-v1-" + hashlib.sha256(identity.encode()).hexdigest()
        now, digest, count, previous = utc_iso(self.now_fn()), hashlib.sha256(), 0, None
        with self._lock, self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            existing = conn.execute("SELECT * FROM fb_auto_metric_generation WHERE generation_key=?", (generation_key,)).fetchone()
            if existing and existing["status"] == "ready":
                self._activate_metric_generation(conn, platform=platform, day=day, product=product, generation_id=int(existing["id"]), refreshed_at_utc=str(existing["refreshed_at_utc"]), activated_at_utc=now); conn.commit()
                return {"id": int(existing["id"]), "status": "ready", "row_count": int(existing["row_count"]), "checksum": existing["checksum"], "idempotent": True}
            if existing:
                raise StoreError("fb_auto_metric_generation_incomplete", "同一指标代次尚未READY，拒绝覆盖并需repair使用新刷新时间", 409)
            cursor = conn.execute("INSERT INTO fb_auto_metric_generation(generation_key,platform,metric_date,product,status,row_count,checksum,refreshed_at_utc,created_at_utc) VALUES(?,?,?,?,'building',0,'',?,?)", (generation_key, platform, day, product, refreshed_at_utc, now))
            generation_id = int(cursor.lastrowid)
            for raw in rows:
                content_id, material_id = str(raw.get("content_id") or "").strip(), str(raw.get("material_id") or "").strip()
                valid_material_id = bool(re.fullmatch(r"[1-9][0-9]*", material_id))
                key = (content_id.encode("utf-8"), len(material_id), material_id)
                if not content_id or not valid_material_id or (previous is not None and key <= previous):
                    raise StoreError("fb_auto_metric_row_invalid", "单日指标行无序、重复或身份无效", 400)
                previous = key
                spend, revenue = format(nonnegative_decimal(raw.get("spend")), "f"), format(nonnegative_decimal(raw.get("af_revenue0")), "f")
                conn.execute("INSERT INTO fb_auto_metric_daily(generation_id,content_id,material_id,spend,af_revenue0) VALUES(?,?,?,?,?)", (generation_id, content_id, material_id, spend, revenue))
                digest.update(json.dumps([content_id, material_id, spend, revenue], ensure_ascii=False, separators=(",", ":")).encode()); digest.update(b"\n"); count += 1
            checksum = digest.hexdigest()
            stored_count = int(conn.execute("SELECT COUNT(*) FROM fb_auto_metric_daily WHERE generation_id=?", (generation_id,)).fetchone()[0])
            if stored_count != count: raise StoreError("fb_auto_metric_checksum_mismatch", "指标缓存完整性校验失败", 500)
            conn.execute("UPDATE fb_auto_metric_generation SET status='ready',row_count=?,checksum=?,ready_at_utc=? WHERE id=?", (count, checksum, now, generation_id))
            self._activate_metric_generation(conn, platform=platform, day=day, product=product, generation_id=generation_id, refreshed_at_utc=refreshed_at_utc, activated_at_utc=now); conn.commit()
        return {"id": generation_id, "status": "ready", "row_count": count, "checksum": checksum, "idempotent": False}

    def load_metric_window(self, *, product: str, platform: int, dates: Sequence[str]):
        from .metrics import MetricTotals, MetricWindow, metric_date as clean_date
        normalized = tuple(dict.fromkeys(clean_date(value) for value in dates))
        if not normalized or product != "Dramawave" or int(platform) != 0:
            raise StoreError("fb_auto_metric_product_unsupported", "指标窗口产品映射未开放", 409)
        placeholders = ",".join("?" for _ in normalized)
        with self.connect() as conn:
            conn.execute("BEGIN")
            pointers = conn.execute(f"SELECT p.metric_date,p.generation_id,g.status FROM fb_auto_metric_active_pointer p JOIN fb_auto_metric_generation g ON g.id=p.generation_id WHERE p.platform=? AND p.product=? AND p.metric_date IN ({placeholders})", (platform, product, *normalized)).fetchall()
            ready = {str(row["metric_date"]): int(row["generation_id"]) for row in pointers if row["status"] == "ready"}
            missing = [day for day in normalized if day not in ready]
            if missing:
                conn.rollback()
                error = StoreError("fb_auto_metric_window_not_ready", "指标窗口缺少完整READY自然日", 409)
                error.conflicts = [{"missing_dates": missing}]
                raise error
            generation_ids = tuple(ready[day] for day in normalized)
            id_placeholders = ",".join("?" for _ in generation_ids)
            rows = conn.execute(f"SELECT content_id,material_id,spend,af_revenue0 FROM fb_auto_metric_daily WHERE generation_id IN ({id_placeholders})", generation_ids).fetchall()
            by_material: Dict[tuple[str, str], Any] = {}
            by_drama: Dict[str, Any] = {}
            from decimal import Decimal
            for row in rows:
                content_id, material_id = str(row["content_id"]), str(row["material_id"])
                spend, revenue = Decimal(str(row["spend"])), Decimal(str(row["af_revenue0"]))
                old = by_material.get((content_id, material_id), MetricTotals())
                by_material[(content_id, material_id)] = MetricTotals(old.spend + spend, old.revenue + revenue)
                old_drama = by_drama.get(content_id, MetricTotals())
                by_drama[content_id] = MetricTotals(old_drama.spend + spend, old_drama.revenue + revenue)
            conn.commit()
        return MetricWindow(generation_ids, normalized, by_drama, by_material)

    def enqueue_due_slots(self, *, live_enabled: bool, at: Optional[datetime] = None, prepare_ahead_seconds: int = 14400, prebuild_days_ahead: int = 1, max_catchup_minutes: int = 180) -> Dict[str, Any]:
        """Fast durable scheduler: SQLite only, no MySQL/GPU/Graph work."""
        if not live_enabled:
            return {"ok": True, "status": "live_gate_closed", "enqueued": 0, "missed": 0, "skipped_today_templates": 0}
        current = (at or self.now_fn()).astimezone(UTC).replace(second=0, microsecond=0)
        try:
            days_ahead = int(prebuild_days_ahead)
        except (TypeError, ValueError):
            raise StoreError("fb_auto_prebuild_days_invalid", "按自然日提前制作配置无效", 500) from None
        if not 0 <= days_ahead <= 7:
            raise StoreError("fb_auto_prebuild_days_invalid", "按自然日提前制作配置无效", 500)
        target_count = self._enqueue_target_day(current)
        result = self._enqueue_calendar_due_slots(current, days_ahead) if days_ahead else self._enqueue_rolling_due_slots(current, prepare_ahead_seconds, max_catchup_minutes)
        result["enqueued"] += target_count
        result["target_day_enqueued"] = target_count
        return result

    def _enqueue_target_day(self, current):
        day = current.astimezone(BEIJING).date().isoformat()
        with self._lock, self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            if not target_daily.is_active(conn, day):
                return 0
            rows = conn.execute("SELECT t.*,v.config_json FROM fb_auto_template t JOIN fb_auto_template_version v ON v.template_id=t.id AND v.version=t.current_version WHERE t.status='enabled'").fetchall()
            count, now = 0, utc_iso(self.now_fn())
            for row in rows:
                config = _loads(row["config_json"], {})
                frozen = target_daily.get_day_plan(conn, target_schedule.source_key(row["id"]), day)
                prior = conn.execute("SELECT template_version FROM fb_auto_due_slot WHERE template_id=? AND schedule_policy=? AND slot_key LIKE ? ORDER BY id LIMIT 1", (row["id"], target_daily.POLICY, f"auto:target:{day}:%")).fetchone()
                version = int(frozen["config_version"]) if frozen else int(prior[0]) if prior else int(row["current_version"])
                if frozen:
                    config = frozen["config"]
                elif prior:
                    config = _loads(conn.execute("SELECT config_json FROM fb_auto_template_version WHERE template_id=? AND version=?", (row["id"], version)).fetchone()[0], {})
                if config.get("schedule", {}).get("mode") != "random":
                    continue
                if not frozen and not prior and datetime.fromisoformat(row["updated_at_utc"]).astimezone(BEIJING).date().isoformat() >= day:
                    continue
                for ordinal in range(int(config["schedule"]["daily_count"])):
                    cur = conn.execute("INSERT OR IGNORE INTO fb_auto_due_slot(template_id,template_version,slot_key,planned_publish_at_utc,status,schedule_policy,created_at_utc,updated_at_utc) VALUES(?,?,?,?,'pending',?,?,?)", (row["id"], version, target_schedule.run_slot(day, ordinal), utc_iso(datetime.fromisoformat(target_daily.utc_at(day).replace('Z','+00:00'))), target_daily.POLICY, now, now))
                    count += cur.rowcount
            conn.commit()
            return count

    def _enqueue_calendar_due_slots(self, current: datetime, days_ahead: int) -> Dict[str, Any]:
        """Enumerate Beijing calendar slots directly; never scan the horizon minute by minute."""
        local_now = current.astimezone(BEIJING)
        local_dates = [(local_now.date() + timedelta(days=offset)).isoformat() for offset in range(days_ahead + 1)]
        today_start_utc = local_now.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(UTC)
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT t.id,t.current_version,t.updated_at_utc,v.config_json FROM fb_auto_template t JOIN fb_auto_template_version v ON v.template_id=t.id AND v.version=t.current_version WHERE t.status='enabled' ORDER BY t.id"
            ).fetchall()
        candidates: List[tuple[int, int, str, str, str, bool]] = []
        skipped_today_template_ids: set[int] = set()
        for row in rows:
            template_id, version = int(row["id"]), int(row["current_version"])
            config = _loads(row["config_json"], {})
            activation_stamp = str(row["updated_at_utc"] or "")
            try:
                activation_at = datetime.fromisoformat(activation_stamp)
                skip_today = activation_at.tzinfo is None or activation_at.astimezone(UTC) >= today_start_utc
            except (TypeError, ValueError):
                skip_today = True
            if skip_today:
                skipped_today_template_ids.add(template_id)
            for local_date in local_dates:
                with self.connect() as policy_conn:
                    frozen_day = target_daily.get_day_plan(policy_conn, target_schedule.source_key(template_id), local_date)
                    pending_day = policy_conn.execute("SELECT 1 FROM fb_auto_due_slot WHERE template_id=? AND schedule_policy=? AND slot_key LIKE ? LIMIT 1", (template_id, target_daily.POLICY, f"auto:target:{local_date}:%")).fetchone()
                    target_random = (frozen_day is not None or pending_day is not None or config.get("schedule", {}).get("mode") == "random") and target_daily.is_active(policy_conn, local_date)
                if target_random:
                    continue
                is_today = local_date == local_dates[0]
                if is_today and skip_today:
                    continue
                for minute in self.schedule_times(template_id, version, config, local_date):
                    planned_local = datetime.fromisoformat(f"{local_date}T{minute}:00").replace(tzinfo=BEIJING)
                    planned_utc = planned_local.astimezone(UTC)
                    if planned_utc < current:
                        continue
                    candidates.append((template_id, version, f"auto:v{version}:{local_date}:{minute}", utc_iso(planned_utc), activation_stamp, is_today))
        now, enqueued = utc_iso(self.now_fn()), 0
        with self._lock, self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            enabled = {
                (int(item[0]), int(item[1])): str(item[2] or "")
                for item in conn.execute("SELECT id,current_version,updated_at_utc FROM fb_auto_template WHERE status='enabled'")
            }
            for template_id, version, slot_key, planned_at, activation_stamp, is_today in candidates:
                if (template_id, version) not in enabled:
                    continue
                if is_today and enabled[(template_id, version)] != activation_stamp:
                    skipped_today_template_ids.add(template_id)
                    continue
                conn.execute(
                    "INSERT OR IGNORE INTO fb_auto_due_slot(template_id,template_version,slot_key,planned_publish_at_utc,status,created_at_utc,updated_at_utc) VALUES(?,?,?,?, 'pending',?,?)",
                    (template_id, version, slot_key, planned_at, now, now),
                )
                enqueued += int(conn.execute("SELECT changes()").fetchone()[0] > 0)
            conn.commit()
        planned_through = (local_now + timedelta(days=days_ahead)).replace(hour=23, minute=59, second=0, microsecond=0).astimezone(UTC)
        return {
            "ok": True,
            "status": "scheduled",
            "schedule_mode": "beijing_calendar",
            "prebuild_days_ahead": days_ahead,
            "enqueued": enqueued,
            "missed": 0,
            "skipped_today_templates": len(skipped_today_template_ids),
            "planned_through_utc": utc_iso(planned_through),
            "planned_through_local_date": local_dates[-1],
        }

    def _enqueue_rolling_due_slots(self, current: datetime, prepare_ahead_seconds: int, max_catchup_minutes: int) -> Dict[str, Any]:
        if not 3600 <= int(prepare_ahead_seconds) <= 86400:
            raise StoreError("fb_auto_prepare_ahead_invalid", "提前制作窗口配置无效", 500)
        target = (current + timedelta(seconds=int(prepare_ahead_seconds))).replace(second=0, microsecond=0)
        state_key, now = "scheduler-v1", utc_iso(self.now_fn())
        with self._lock, self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            state = conn.execute("SELECT watermark_minute_utc FROM fb_auto_scheduler_state WHERE state_key=?", (state_key,)).fetchone()
            watermark = datetime.fromisoformat(state[0]).astimezone(UTC) if state else current - timedelta(minutes=1)
            first = watermark + timedelta(minutes=1)
            missed = 0
            if first < current - timedelta(minutes=max_catchup_minutes - 1):
                old_first = first
                first = current - timedelta(minutes=max_catchup_minutes - 1)
                rows = conn.execute("SELECT t.id,t.current_version FROM fb_auto_template t WHERE t.status='enabled'").fetchall()
                for row in rows:
                    key = f"missed:v{int(row['current_version'])}:{old_first.isoformat()}:{first.isoformat()}"
                    conn.execute("INSERT OR IGNORE INTO fb_auto_due_slot(template_id,template_version,slot_key,planned_publish_at_utc,status,error_code,created_at_utc,updated_at_utc) VALUES(?,?,?,?, 'missed','fb_auto_due_slot_too_old',?,?)", (int(row["id"]), int(row["current_version"]), key, utc_iso(first), now, now))
                    missed += int(conn.execute("SELECT changes()").fetchone()[0] > 0)
            conn.commit()
        enqueued = 0
        # Rescan the complete future prepare window every tick. Versioned slot keys
        # keep this cheap/idempotent and let a newly enabled version replace stale
        # future intentions even when the watermark already points beyond them.
        cursor = min(first, current)
        while cursor <= target:
            for due in self.due_templates(cursor):
                with self.connect() as conn:
                    conn.execute("INSERT OR IGNORE INTO fb_auto_due_slot(template_id,template_version,slot_key,planned_publish_at_utc,status,created_at_utc,updated_at_utc) VALUES(?,?,?,?, 'pending',?,?)", (due["template_id"], due["template_version"], due["slot_key"], utc_iso(cursor), now, now))
                    enqueued += int(conn.execute("SELECT changes()").fetchone()[0] > 0)
            cursor += timedelta(minutes=1)
        with self.connect() as conn:
            conn.execute("INSERT INTO fb_auto_scheduler_state(state_key,watermark_minute_utc,updated_at_utc) VALUES(?,?,?) ON CONFLICT(state_key) DO UPDATE SET watermark_minute_utc=excluded.watermark_minute_utc,updated_at_utc=excluded.updated_at_utc", (state_key, utc_iso(target), now))
        return {"ok": True, "status": "scheduled", "schedule_mode": "rolling", "prebuild_days_ahead": 0, "enqueued": enqueued, "missed": missed, "skipped_today_templates": 0, "watermark_minute_utc": utc_iso(target), "planned_through_utc": utc_iso(target)}

    def enqueue_manual_due_slot(self, template_id: int, actor: ActorScope, *, expected_template_version: int, operation_id: str) -> Dict[str, Any]:
        operation = str(operation_id or "").strip().lower()
        if not re.fullmatch(r"[a-z0-9][a-z0-9._:-]{15,99}", operation):
            raise StoreError("invalid_request", "手动执行operation_id无效", 400)
        now = utc_iso(self.now_fn())
        with self._lock, self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            template = self._template_row(conn, template_id, actor)
            if int(template["current_version"]) != int(expected_template_version):
                raise StoreError("fb_auto_template_version_conflict", "模板版本冲突", 409)
            if template["status"] != "enabled":
                raise StoreError("fb_auto_manual_template_disabled", "模板已停用，请先重新启用后再手动执行", 409)
            slot_key = f"manual:v{int(template['current_version'])}:{operation}"
            conn.execute("INSERT OR IGNORE INTO fb_auto_due_slot(template_id,template_version,slot_key,planned_publish_at_utc,status,trigger_type,created_at_utc,updated_at_utc) VALUES(?,?,?,?, 'pending','manual',?,?)", (template_id, int(template["current_version"]), slot_key, now, now, now))
            inserted = bool(conn.execute("SELECT changes()").fetchone()[0])
            row = conn.execute("SELECT id,status,run_id FROM fb_auto_due_slot WHERE template_id=? AND slot_key=?", (template_id, slot_key)).fetchone()
            conn.commit()
        return {"ok": True, "due_slot_id": int(row["id"]), "status": row["status"], "run_id": int(row["run_id"]) if row["run_id"] else None, "operation_id": operation, "idempotent": not inserted}

    def claim_due_slot(self, worker_id: str, lease_seconds: int = 900, *, max_late_seconds: int | None = None) -> Optional[Dict[str, Any]]:
        now_dt, now = self.now_fn(), utc_iso(self.now_fn())
        lease = utc_iso(now_dt + timedelta(seconds=lease_seconds))
        cutoff = self._late_cutoff(max_late_seconds)
        with self._lock, self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            self._expire_late_auto_work(conn, now, cutoff)
            # Every target slot for a template/day is admitted at the same midnight.
            # Freeze earlier selections first, even when their retry or lease is later.
            row = conn.execute("""
                SELECT d.*,t.owner_user_id,t.scope_is_admin FROM fb_auto_due_slot d
                JOIN fb_auto_template t ON t.id=d.template_id
                    AND (t.status='enabled' OR (t.status='disabled' AND d.trigger_type='manual' AND d.candidate_json IS NOT NULL))
                    AND (t.current_version=d.template_version OR d.schedule_policy='target_midnight_v1' OR d.trigger_type='manual' OR d.status='preparing')
                WHERE ((d.status='pending' AND (d.available_at_utc='' OR d.available_at_utc<=?))
                    OR (d.status='preparing' AND d.lease_expires_at_utc<?))
                  AND (d.schedule_policy='target_midnight_v1' OR d.trigger_type='manual' OR d.planned_publish_at_utc>=?)
                  AND (d.schedule_policy<>'target_midnight_v1' OR NOT EXISTS (
                      SELECT 1 FROM fb_auto_due_slot earlier
                      WHERE earlier.template_id=d.template_id AND earlier.schedule_policy=d.schedule_policy
                        AND earlier.status IN ('pending','preparing')
                        -- Target keys have the form auto:target:YYYY-MM-DD:<ordinal>.
                        AND earlier.slot_key>=substr(d.slot_key,1,23)
                        AND earlier.slot_key<substr(d.slot_key,1,23)||':'
                        AND CAST(substr(earlier.slot_key,24) AS INTEGER)<CAST(substr(d.slot_key,24) AS INTEGER)
                  ))
                ORDER BY MAX(d.planned_publish_at_utc,d.available_at_utc),d.id LIMIT 1
            """, (now, now, cutoff)).fetchone()
            if row is None:
                conn.commit(); return None
            # BEGIN IMMEDIATE keeps the eligibility and version checks above valid until commit.
            updated = conn.execute("""UPDATE fb_auto_due_slot SET status='preparing',lease_owner=?,
                lease_expires_at_utc=?,updated_at_utc=? WHERE id=?""", (worker_id, lease, now, int(row["id"]))).rowcount
            if updated != 1:
                conn.rollback(); return None
            claimed = conn.execute("SELECT d.*,t.owner_user_id,t.scope_is_admin FROM fb_auto_due_slot d JOIN fb_auto_template t ON t.id=d.template_id WHERE d.id=?", (int(row["id"]),)).fetchone()
            conn.commit(); return dict(claimed)

    def complete_due_slot(self, due_id: int, *, run_id: int | None = None, error_code: str = "", error_message: str = "", expected_lease_owner: str | None = None, expected_lease_expires_at_utc: str | None = None) -> bool:
        now = utc_iso(self.now_fn())
        with self._lock, self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            due = conn.execute("SELECT template_id,template_version,status,lease_owner,lease_expires_at_utc,schedule_policy FROM fb_auto_due_slot WHERE id=?", (due_id,)).fetchone()
            if (due is None or due["status"] != "preparing"
                    or (expected_lease_owner is not None and str(due["lease_owner"] or "") != str(expected_lease_owner))
                    or (expected_lease_expires_at_utc is not None and str(due["lease_expires_at_utc"] or "") != str(expected_lease_expires_at_utc))):
                conn.commit()
                return False
            template = conn.execute("SELECT current_version FROM fb_auto_template WHERE id=?", (int(due["template_id"]),)).fetchone()
            version_changed = template is None
            status = "missed" if version_changed else ("prepared" if run_id else "failed")
            final_error = "fb_auto_due_slot_template_changed" if version_changed else str(error_code)[:96]
            updated = conn.execute("UPDATE fb_auto_due_slot SET status=?,run_id=?,error_code=?,error_message=?,lease_owner='',lease_expires_at_utc='',updated_at_utc=? WHERE id=? AND status='preparing' AND lease_owner=? AND lease_expires_at_utc=?", (status, run_id if not version_changed else None, final_error, str(error_message)[:500], now, due_id, str(due["lease_owner"] or ""), str(due["lease_expires_at_utc"] or ""))).rowcount
            conn.commit()
            return updated == 1

    def defer_due_slot(self, due_id: int, error_code: str, *, delay_seconds: int = 300, expected_lease_owner: str | None = None, expected_lease_expires_at_utc: str | None = None) -> bool:
        if error_code == 'fb_auto_catalog_refresh_pending':
            delay_seconds = 60
        elif error_code == 'fb_auto_metric_window_not_ready':
            local_now = self.now_fn().astimezone(BEIJING)
            if local_now.hour == 0 and 33 <= local_now.minute <= 40:
                delay_seconds = 60
        available = utc_iso(self.now_fn() + timedelta(seconds=max(60, min(int(delay_seconds), 3600))))
        with self._lock, self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            sql = "UPDATE fb_auto_due_slot SET status='pending',error_code=?,available_at_utc=?,lease_owner='',lease_expires_at_utc='',updated_at_utc=? WHERE id=? AND status='preparing'"
            params: List[Any] = [str(error_code)[:96], available, utc_iso(self.now_fn()), due_id]
            if expected_lease_owner is not None:
                sql += " AND lease_owner=?"
                params.append(str(expected_lease_owner))
            if expected_lease_expires_at_utc is not None:
                sql += " AND lease_expires_at_utc=?"
                params.append(str(expected_lease_expires_at_utc))
            updated = conn.execute(sql, params).rowcount
            conn.commit()
            return updated == 1

    def schedule_times(self, template_id: int, version: int, config: Mapping[str, Any], local_date: str) -> List[str]:
        schedule = config["schedule"]
        if schedule["mode"] == "fixed":
            return list(schedule["times"])
        with self._lock, self.connect() as conn:
            row = conn.execute("SELECT times_json FROM fb_auto_schedule_plan WHERE template_id=? AND template_version=? AND local_date=?", (template_id, version, local_date)).fetchone()
            if row:
                return list(_loads(row[0], []))
            start_h, start_m = map(int, schedule["start"].split(":")); end_h, end_m = map(int, schedule["end"].split(":"))
            choices = [minute for minute in range(start_h * 60 + start_m, end_h * 60 + end_m + 1) if minute % 60 != 0]
            count = int(schedule["daily_count"])
            if count > len(choices):
                raise StoreError("fb_auto_schedule_window_too_small", "随机发布时间窗口不足", 400)
            size = len(choices)
            next_index = [bisect_left(choices, minute + 60) for minute in choices]
            ways = [[0] * (count + 1) for _ in range(size + 1)]
            ways[size][0] = 1
            for index in range(size - 1, -1, -1):
                ways[index][0] = 1
                for remaining in range(1, count + 1):
                    ways[index][remaining] = (
                        ways[index + 1][remaining]
                        + ways[next_index[index]][remaining - 1]
                    )
            if ways[0][count] == 0:
                raise StoreError("fb_auto_schedule_window_too_small", "随机发布时间窗口无法生成安全间隔", 400)
            selected = []
            index, remaining = 0, count
            while remaining:
                take_ways = ways[next_index[index]][remaining - 1]
                skip_ways = ways[index + 1][remaining]
                if self.rng.randrange(take_ways + skip_ways) < take_ways:
                    selected.append(choices[index])
                    index = next_index[index]
                    remaining -= 1
                else:
                    index += 1
            times = [f"{minute // 60:02d}:{minute % 60:02d}" for minute in selected]
            conn.execute("INSERT OR IGNORE INTO fb_auto_schedule_plan VALUES(?,?,?,?,?)", (template_id, version, local_date, json.dumps(times), utc_iso(self.now_fn())))
            stored = conn.execute("SELECT times_json FROM fb_auto_schedule_plan WHERE template_id=? AND template_version=? AND local_date=?", (template_id, version, local_date)).fetchone()
            return list(_loads(stored[0], []))

    def due_templates(self, at: Optional[datetime] = None) -> List[Dict[str, Any]]:
        current = (at or self.now_fn()).astimezone(BEIJING)
        date, minute = current.strftime("%Y-%m-%d"), current.strftime("%H:%M")
        with self.connect() as conn:
            rows = conn.execute("SELECT t.*,v.config_json FROM fb_auto_template t JOIN fb_auto_template_version v ON v.template_id=t.id AND v.version=t.current_version WHERE t.status='enabled' ORDER BY t.id").fetchall()
        result = []
        for row in rows:
            config = _loads(row["config_json"], {})
            with self.connect() as conn:
                frozen_day = target_daily.get_day_plan(conn, target_schedule.source_key(row["id"]), date)
                pending_day = conn.execute("SELECT 1 FROM fb_auto_due_slot WHERE template_id=? AND schedule_policy=? AND slot_key LIKE ? LIMIT 1", (row["id"], target_daily.POLICY, f"auto:target:{date}:%")).fetchone()
                if (frozen_day is not None or pending_day is not None or config.get("schedule", {}).get("mode") == "random") and target_daily.is_active(conn, date):
                    continue
            if minute in self.schedule_times(int(row["id"]), int(row["current_version"]), config, date):
                result.append({"template_id": int(row["id"]), "template_version": int(row["current_version"]), "slot_key": f"auto:v{int(row['current_version'])}:{date}:{minute}", "actor": ActorScope("scheduler", "自动调度", bool(row["scope_is_admin"]), str(row["owner_user_id"]))})
        return result


__all__ = ["ActorScope", "FBAutoPostStore", "StoreError", "utc_iso"]
