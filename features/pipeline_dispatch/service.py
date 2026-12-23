"""Loopback authority for authenticated worker nodes and the UI gateway."""
import argparse
import base64
import contextlib
import hashlib
import hmac
import json
import os
import re
import secrets
import signal
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .core import DispatchStore, DispatchError, dumps
from .diagnostics import failure_fields
from . import media_gate


class Coordinator:
    def __init__(self, store, registry, *, internal_token, master_key, owner_resolver=None):
        if len(internal_token) < 32 or len(master_key) < 32:
            raise ValueError("pipeline authority credentials missing")
        self.store, self.registry = store, registry
        self.registry.fb_recovery_guard = self.fb_recovery_guard
        self.owner_resolver = owner_resolver
        self.internal_token, self.master_key = internal_token, master_key.encode()
        self.stopping = threading.Event()
        self._last_capacity = 0
        self._reconcile_cursor = 0
        self._reconcile_due = None
        with contextlib.closing(self.store.connect()) as c:
            c.execute("CREATE TABLE IF NOT EXISTS pipeline_collector_state (id INTEGER PRIMARY KEY CHECK(id=1), value_json TEXT NOT NULL)")
            state = c.execute("SELECT value_json FROM pipeline_collector_state WHERE id=1").fetchone()
        if state and hasattr(registry, "restore_cursors"):
            registry.restore_cursors(json.loads(state[0]))

    def fb_recovery_guard(self, job, claim, current):
        with contextlib.closing(self.store.connect()) as c:
            row = self.store._validate_claim(c, claim)
            return self.store._fb_recovered_history_only(c, row, current)

    def recover_prepared(self, job):
        """A native committed artifact survives loss of the coordinator ACK."""
        if job["stage"] != "prepare":
            return False
        observed = self.registry.reconcile(job)
        proof = observed.get("canonical_receipt", {})
        offer = observed.get("next_offer") or {}
        artifact = offer.get("artifact") or {}
        if not artifact.get("sha256"):
            artifact = (observed.get("result") or {}).get("artifact") or {}
        qualified = (isinstance(artifact, dict)
                     and isinstance(artifact.get("size"), int) and not isinstance(artifact.get("size"), bool)
                     and artifact["size"] > 0 and isinstance(artifact.get("sha256"), str)
                     and re.fullmatch(r"[a-f0-9]{64}", artifact["sha256"])
                     and str(artifact.get("url", "")).startswith("https://"))
        if (proof.get("source_key") != job["source_key"] or offer.get("source_key") != job["source_key"]
                or observed.get("metadata_only") or observed.get("definitive_failure") or not qualified
                or not (observed.get("dispatch_completed") or offer.get("stage") == "publish"
                        or (observed.get("result") or {}).get("preparation_completed") is True)):
            return False
        frozen = job.get("payload", {})
        expected = frozen.get("expected_profile") or frozen.get("request", {}).get("expected_profile")
        if expected and artifact.get("profile") != expected:
            raise DispatchError("canonical_artifact_profile_changed")
        result = {"artifact": artifact, "canonical_receipt": dumps(proof), "dispatch_completed": True}
        receipt_id = "native-prepared-%s-%s" % (job["id"], job["generation"])
        self.store.complete(job, receipt_id, result, canonical_verified=True)
        self.store.offer(offer)
        return True

    def node_key(self, node_id, version=1):
        return base64.urlsafe_b64encode(hmac.new(self.master_key, (node_id + ":" + str(version)).encode(), hashlib.sha256).digest()).decode()

    def observe_fb(self, job, observed):
        offer = observed.get("next_offer") or {}
        if job.get("channel") == "fb" and offer.get("source_key") == job.get("source_key"):
            self.store.offer(offer)

    def authenticate(self, token):
        if secrets.compare_digest(token, self.internal_token):
            return {"internal": True}
        node = self.store.authenticate_node(token)
        if not node:
            raise DispatchError("authentication_required", status=401)
        return node

    def offer_youtube_cover(self, task_id):
        if not isinstance(task_id, str) or not re.fullmatch(r"[0-9a-f]{32}", task_id):
            raise DispatchError("invalid_youtube_preparation_id", status=400)
        adapter = self.registry.adapters[("youtube", "preparation")]
        row = adapter.read(task_id)
        if not row or row.get("state") != "queued_generation":
            return {"offered": False}
        offer = adapter.project(row)
        if not offer:
            return {"offered": False}
        if self.owner_resolver:
            offer, = self.owner_resolver.resolve([offer])
        job = self.store.offer(offer)
        return {"offered": bool(job)}

    def _project(self, offers):
        """Short local transactions. Never wait for a native RPC under the writer lock."""
        if not offers:
            return {}
        errors = {}
        pos = 0
        with contextlib.closing(self.store.connect()) as c:
            while pos < len(offers):
                with c:
                    c.execute("BEGIN IMMEDIATE")
                    deadline = time.monotonic() + 0.020
                    for _ in range(min(16, len(offers) - pos)):
                        offer = offers[pos]
                        pos += 1
                        c.execute("SAVEPOINT observe_job")
                        try:
                            projected = self.store.offer(offer, _connection=c)
                            if projected and offer.get("publish_id") and (offer.get("status") == "published" or offer.get("video_published")):
                                proof = {"source_key": offer["source_key"], "publish_id": offer["publish_id"],
                                         "published_at": offer.get("finished_at"),
                                         "video_published_at": offer.get("video_published_at"), "historical": True}
                                self.store.record_publication(projected["id"], proof, canonical_verified=True, _connection=c)
                        except (DispatchError, ValueError, KeyError, sqlite3.IntegrityError) as exc:
                            c.execute("ROLLBACK TO observe_job")
                            source = getattr(self.registry, "offer_sources", {}).get(id(offer))
                            if not source:
                                raise
                            if source not in errors:
                                print("pipeline_collection_item_failed", source, type(exc).__name__, flush=True)
                            errors[source] = "projection_failed"
                        c.execute("RELEASE observe_job")
                        if time.monotonic() >= deadline:
                            break
                # Yield to claims/heartbeats already waiting for this writer.
                time.sleep(0.001)
        return errors

    def scan(self):
        started = time.monotonic()
        offers = self.registry.scan(limit=200)
        if self.owner_resolver:
            offers = self.owner_resolver.resolve(offers)
        scanned = time.monotonic()
        errors = {**self.registry.errors, **self._project(offers)}
        collection = self.registry.collection_status() if hasattr(self.registry, "collection_status") else {}
        for channel, family in self.registry.adapters:
            progress = collection.get(channel + ":" + family, {})
            state = "collecting" if progress.get("recent_complete") is False else "backfilling" if progress.get("history_complete") is False else "ready"
            self.store.source_health(channel, family, errors.get(channel + ":" + family, ""), state)
        projected = time.monotonic()
        self.store.expire()
        if hasattr(self.registry, "export_cursors"):
            with self.store.transaction() as c:
                c.execute("INSERT INTO pipeline_collector_state VALUES(1,?) ON CONFLICT(id) DO UPDATE SET value_json=excluded.value_json", (dumps(self.registry.export_cursors()),))
        if time.monotonic() - self._last_capacity >= 60:
            self.store.adapt_capacity()
            self._last_capacity = time.monotonic()
        if self._reconcile_due is not None:
            self._reconcile_due.set()
        else:
            self._reconcile()
        elapsed = time.monotonic() - started
        print("pipeline_collection_slow" if elapsed >= 45 else "pipeline_collection",
              "rows=%d errors=%d read=%.2fs project=%.2fs total=%.2fs" %
              (len(offers), len(errors), scanned-started, projected-scanned, elapsed), flush=True)

    def _reconcile(self):
        # Read back the owning ledger for submitted platform work. A node loss
        # never causes another publish claim, even when the lease is expired.
        pending = self.store.reconciliation_jobs(limit=100, after_id=self._reconcile_cursor)
        self._reconcile_cursor = pending[-1]["id"] if pending else 0
        # A receipt can precede workflow closure. Route verified FB changes
        # through the same owning-driver read-back without moving its regular cursor.
        if hasattr(self.store, "recent_fb_reconciliations"):
            recent = self.store.recent_fb_reconciliations()
            ids = {job["id"] for job in recent}
            pending = recent + [job for job in pending if job["id"] not in ids]
        for job in pending:
            if self.stopping.is_set():
                break
            try:
                result = self.registry.reconcile(job)
                self.observe_fb(job, result)
                proof = result.get("canonical_receipt", {})
                if proof.get("publish_id") and (result.get("published") or proof.get("video_published")):
                    self.store.record_publication(job["id"], proof, canonical_verified=True)
                self.store.reconcile_native(job["id"], result)
                if result.get("continuation"):
                    self.store.rearm_native_schedule(job, result)
            except Exception:
                pass

    def run_reconciler(self):
        # One serialized read-back loop. Multiple collector ticks during a
        # slow native call coalesce into one wakeup, never parallel replays.
        while not self.stopping.is_set():
            if not self._reconcile_due.wait(1):
                continue
            self._reconcile_due.clear()
            started = time.monotonic()
            try:
                self._reconcile()
            except Exception as exc:
                print("pipeline_reconciliation_failed", type(exc).__name__, flush=True)
            elapsed = time.monotonic() - started
            if elapsed >= 45:
                print("pipeline_reconciliation_slow seconds=%.1f" % elapsed, flush=True)

    def collect_fb_receipts(self, adapter, limit=200):
        """Only append matched publication facts. No claims, offers or driver calls.

        The regular owning-driver read-back remains responsible for closing
        workflows and releasing resources. The rotating scan stays as fallback.
        """
        with adapter.connect() as native:
            native.execute("BEGIN")
            rows, cursor = adapter.changed_fb_receipts(native, limit)
        family = adapter.spec.family
        if not cursor:
            return False
        accepted, rejected = 0, 0
        if rows:
            with contextlib.closing(self.store.connect()) as c:
                for row in rows:
                    if self.stopping.is_set():
                        return False
                    source_id = str(row["source_id"])
                    source = "fb:" + family + ":" + source_id
                    # Match the existing publish-stage identity, never synthesize
                    # an executable job for a native task that has not arrived.
                    job = c.execute(
                        "SELECT j.id FROM pipeline_job j LEFT JOIN pipeline_publication p "
                        "ON p.source_key=j.source_key WHERE j.source_key=? AND j.stage='publish' "
                        "AND j.channel='fb' AND j.family=? AND j.source_id=? "
                        "AND (p.source_key IS NULL OR p.published_at='')", (source, family, source_id)).fetchone()
                    if not job:
                        continue
                    proof = dict(source_key=source, publish_id=row["graph_post_id"],
                                 published_at=row["published_at"], historical=True)
                    try:
                        with c:
                            c.execute("BEGIN IMMEDIATE")
                            self.store.record_publication(job["id"], proof, canonical_verified=True, _connection=c)
                        accepted += 1
                    except (DispatchError, ValueError, sqlite3.IntegrityError) as exc:
                        rejected += 1
                        print("pipeline_fb_receipt_conflict", source, type(exc).__name__, flush=True)
        # A transient DB failure retries the page; a single invalid record is
        # logged above and can still be sampled by the regular native scanner.
        adapter.cursor_state["receipts"] = cursor
        if accepted or rejected or len(rows) == limit:
            print("pipeline_fb_receipts", family, "read=%d recorded=%d rejected=%d" %
                  (len(rows), accepted, rejected), flush=True)
        return len(rows) == limit

    def run_fb_receipts(self):
        while not self.stopping.is_set():
            more = False
            for family in ("auto", "video"):
                adapter = self.registry.adapters.get(("fb", family))
                if adapter:
                    try:
                        more |= self.collect_fb_receipts(adapter)
                    except Exception as exc:
                        print("pipeline_fb_feed_unavailable", family, type(exc).__name__, flush=True)
            self.stopping.wait(0.25 if more else 5)

    def run_collector(self):
        while not self.stopping.is_set():
            try:
                self.scan()
            except Exception as exc:
                # Never expose source URLs, tokens, or raw driver exception text.
                print("pipeline_collection_failed", type(exc).__name__, flush=True)
            self.stopping.wait(15)

    def deliver_media(self, job, ticket, decision):
        adapter = self.registry._adapter(job)
        try:
            row = adapter.read(job["source_id"])
            offer = adapter.project(row) if row else None
            kind = decision["kind"]
            applied_here = False
            if kind == "refresh":
                result = {"refreshed":True} if offer else {"skipped":True,"reason":"canonical_task_missing"}
            else:
                if not adapter.driver or getattr(adapter.driver,"control_only",False):
                    raise RuntimeError("canonical_execution_not_connected")
                # The canonical owner checks its current schedule, lease and any
                # existing ticket atomically. Retry exactly the same ticket after
                # a transport failure, even if a subsequent scan advanced status.
                native = {k:job[k] for k in ("id","channel","family","source_key","source_id","stage","generation")}
                native["publish_at"] = decision.get("publish_at","")
                native["observed_publish_at"] = (offer or {}).get("media_publish_at","")
                native["media_target"] = {k:str(row[k]) for k in ("material_id","content_id","template_version","account_id","page_id") if row and row.get(k)}
                if kind == "select_source":
                    selection = adapter.driver.call("media-context",{"job":native,"deadline":decision["deadline"],"decision_id":ticket})
                    if any(selection.get(k) for k in ("retry","skipped","already_started","schedule_changed")):
                        result = selection
                    else:
                        result = {"selected":True}
                else:
                    result = adapter.driver.call("media-decision",{"job":native,"decision":decision,"decision_id":ticket})
                    applied_here = bool(result.get("applied"))
                row = adapter.read(job["source_id"])
                offer = adapter.project(row) if row else None
                if kind == "select_source" and result.get("selected") and offer:
                    context = selection.get("context") or selection.get("media_context")
                    if context and context.get("source_identity"):
                        offer["media_context"] = context
                    if (job["channel"], job["family"]) == ("tt", "auto"):
                        from .adapters import canonical_fingerprint
                        before = (job.get("payload") or {}).get("canonical_fingerprint")
                        # Selection legitimately adds material/content, before a
                        # renderer has ever claimed this task. Nothing else in
                        # its account/template/source identity may change.
                        if (row.get("status") == "reserved" and row.get("material_id") and row.get("content_id")
                                and not any(row.get(k) for k in ("gpu_job_id", "source_media_url", "prepared_media_url",
                                    "claim_token", "unknown_outcome", "publish_id", "publish_attempt_count", "preparation_attempt_count"))
                                and canonical_fingerprint(dict(row, material_id="", content_id=""), adapter.spec.identity) == before):
                            offer["tt_selection_from_fingerprint"] = before
                if applied_here:
                    artifact = (offer or {}).get("artifact") or {}
                    expected = result.get("artifact") or decision.get("artifact") or {}
                    matches = all(artifact.get(k) == expected[k] for k in ("sha256","url") if expected.get(k))
                    if not (offer and offer["source_key"] == job["source_key"] and offer["stage"] == "publish" and matches):
                        result = {"retry": True, "reason":"canonical_media_readback_pending"}
            if offer:
                self.store.offer(offer)
            media_gate.close(self.store, job, ticket, decision, result)
        except Exception as exc:
            media_gate.close(self.store, job, ticket, decision, {"retry": True, "reason":getattr(exc,"code","canonical_media_unavailable")})

    def run_media_dispatch(self):
        """Media waiting for its deadline must progress even when all renderers are busy."""
        inflight = {}
        with ThreadPoolExecutor(max_workers=8, thread_name_prefix="pipeline-media") as executor:
            while not self.stopping.is_set():
                try:
                    for ticket, future in list(inflight.items()):
                        if future.done():
                            del inflight[ticket]
                            future.result()
                    media_gate.sweep(self.store)
                    for job,ticket,decision in media_gate.pending(self.store,16):
                        if len(inflight)>=8:
                            break
                        if ticket not in inflight:
                            inflight[ticket]=executor.submit(self.deliver_media,job,ticket,decision)
                except Exception:
                    print("pipeline_media_dispatch_failed", flush=True)
                self.stopping.wait(1)

    def reserve_job(self, job):
        try:
            if self.recover_prepared(job):
                return {"job": None, "idle_reason": "canonical_preparation_recovered"}
            with contextlib.closing(self.store.connect()) as c:
                node = c.execute("SELECT capabilities_json FROM pipeline_node WHERE node_id=?", (job["node_id"],)).fetchone()
            capabilities = json.loads(node[0]) if node else []
            from .prepare_routing import backend
            job["executor_backend"] = backend(capabilities)
            job["executor_capabilities"] = capabilities
            descriptor = self.registry.reserve(job, job)
            # Freeze the actual descriptor so subsequent operations are
            # verified against the same body and artifact by native code.
            with self.store.transaction() as c:
                self.store._validate_claim(c, job)
                c.execute("UPDATE pipeline_job SET payload_json=?,artifact_json=? WHERE id=? AND generation=?", (dumps(descriptor), dumps(descriptor.get("artifact", job["artifact"])), job["id"], job["generation"]))
                if descriptor.get("required_capabilities"):
                    c.execute("UPDATE pipeline_job SET capabilities_json=? WHERE id=? AND generation=?", (dumps(descriptor["required_capabilities"]), job["id"], job["generation"]))
            job["payload"] = descriptor
            job["artifact"] = descriptor.get("artifact", job["artifact"])
            required = descriptor.get("required_capabilities") or []
            if not set(required).issubset(capabilities):
                self.store.defer_unstarted(job, required)
                return {"job": None, "idle_reason": "capability_unavailable"}
        except Exception as exc:
            if getattr(exc, "code", "") in {"claim_expired", "claim_conflict"}:
                return {"job": None, "idle_reason": "claim_expired_during_reservation"}
            if (getattr(exc, "code", "") == "tt_auto_metric_window_not_ready"
                    and (job["channel"], job["family"], job["stage"]) == ("tt", "auto", "prepare")):
                observed = self.registry.reconcile(job)
                offer = observed.get("next_offer") or {}
                proof = observed.get("canonical_receipt") or {}
                if (observed.get("canonical_status") == "retry_wait"
                        and proof.get("source_key") == job["source_key"]
                        and not proof.get("publish_id")
                        and not any(offer.get(key) for key in (
                            "unknown_outcome", "publish_id", "source_attempt_count", "reconcile_only"))):
                    self.store.defer_blocked(job, exc.code)
                    return {"job": None, "idle_reason": exc.code}
            if getattr(exc, "code", "") in {"canonical_account_busy", "canonical_source_busy", "canonical_source_unavailable", "x_post_schedule_not_due", "x_post_drama_previous_episode_pending"}:
                reason = exc.code
                self.store.defer_blocked(job, reason)
                return {"job": None, "idle_reason": "account_busy" if reason == "canonical_account_busy" else reason}
            try:
                if self.recover_prepared(job):
                    return {"job": None, "idle_reason": "canonical_preparation_recovered"}
                observed = self.registry.reconcile(job)
                self.observe_fb(job, observed)
                if observed.get("metadata_only"):
                    self.store.skip(job, observed.get("canonical_receipt", {}), canonical_verified=True)
                    return {"job": None, "idle_reason": "canonical_no_candidate"}
            except Exception:
                pass
            self.store.fail(job, getattr(exc, "code", "canonical_reservation_failed"))
            raise DispatchError(getattr(exc, "code", "canonical_reservation_failed")) from None
        return {"job": job}

    def route(self, path, payload, auth):
        if path.startswith("/internal/pipeline-monitor/"):
            if not auth.get("internal"):
                raise DispatchError("internal_gateway_required", status=403)
            actor = payload.get("actor", {})
            if path.endswith("/query"):
                from .views import query
                return query(self.store, payload.get("view"), actor, payload.get("filters", {}))
            if path.endswith("/capacity"):
                from .views import capacity_dto, invalidate_cache
                result = self.store.set_capacity(payload, actor)
                invalidate_cache(self.store)
                return {"ok": True, "capacity": capacity_dto(result)}
            if path.endswith("/enroll") or path.endswith("/nodes/enroll"):
                result = self.store.create_enrollment(payload.get("label"), actor)
                return dict(result, enrollment_url="/internal/pipeline/nodes/enroll")
            raise DispatchError("not_found", status=404)
        prefix = "/internal/pipeline/"
        if not path.startswith(prefix):
            raise DispatchError("not_found", status=404)
        action = path[len(prefix):]
        if action.startswith("admin/"):
            if not auth.get("internal"):
                raise DispatchError("internal_gateway_required", status=403)
            if action == "admin/offer-youtube-cover":
                return self.offer_youtube_cover(payload.get("task_id"))
            from .cutover import Cutover
            controller = Cutover(self)
            if action == "admin/stop-claims":
                self.store.channel_enabled(payload.get("channel"), False)
                return {"accepted": True, "enabled": False}
            if action == "admin/cutover-plan":
                return controller.plan(payload.get("channel"), payload.get("cutoff"), payload.get("grandfathered_source_keys", []))
            if action == "admin/cutover-apply":
                return controller.apply(payload.get("plan_id"), payload.get("sha256"))
            if action == "admin/cutover-enable":
                return controller.enable(payload.get("plan_id"), payload.get("sha256"), preparation_only=payload.get("preparation_only", False))
            raise DispatchError("not_found", status=404)
        node_id = payload.get("node_id")
        if not auth.get("internal") and auth.get("node_id") != node_id:
            raise DispatchError("node_identity_mismatch", status=403)
        if node_id == "cos-cloud":
            if action in {"jobs/begin-operation"} or (action in {"jobs/claim", "workers/drain", "workers/heartbeat"} and payload.get("stage") != "prepare"):
                raise DispatchError("prepare_only_node", status=403)
            if action == "jobs/cos-intent":
                return self.store.cloud_intent(payload)
            if action == "jobs/cos-park":
                return self.store.resume_cloud(payload, park=True)
            if action == "jobs/cos-resume":
                return self.store.resume_cloud(payload)
        delivery_id = payload.get("checkpoint_id") if action == "jobs/checkpoint" else payload.get("receipt_id") if action in ("jobs/complete", "jobs/fail") else None
        if delivery_id:
            delivered = self.store.delivered(payload, delivery_id, payload)
            if delivered:
                return delivered
            rejected = self.store.acknowledge_preparation_rejection(payload, delivery_id, payload, action)
            if rejected:
                return rejected
            obsolete = self.store.acknowledge_obsolete_no_write_delivery(payload, delivery_id, payload, action)
            if obsolete:
                return obsolete
            if action in ("jobs/complete", "jobs/fail"):
                historical = self.store.historical_receipt_claim(payload)
                if historical:
                    if historical["channel"] == "fb" and historical["stage"] == "prepare" and action == "jobs/fail":
                        # Authenticated obsolete local failures are delivery
                        # facts, not permission to fail or unlock a successor.
                        return self.store.save_delivery(payload, delivery_id, payload,
                            {"accepted": True, "historical": True, "superseded": True})
                    observed = self.registry.reconcile(historical)
                    proof = observed.get("canonical_receipt", {})
                    if historical["stage"] == "prepare":
                        offer = observed.get("next_offer") or {}
                        artifact = offer.get("artifact") or {}
                        if not artifact.get("sha256"):
                            artifact = (observed.get("result") or {}).get("artifact") or {}
                        supplied = payload.get("result", {}).get("artifact") or {}
                        if (action != "jobs/complete" or proof.get("source_key") != historical["source_key"]
                                or not (observed.get("dispatch_completed") or offer.get("stage") == "publish"
                                        or (observed.get("result") or {}).get("preparation_completed") is True)
                                or not artifact.get("sha256") or not artifact.get("size") or not artifact.get("url")
                                or any(supplied.get(key) != artifact.get(key) for key in ("sha256", "size", "url"))):
                            raise DispatchError("historical_receipt_requires_reconciliation")
                        self.store.correct_recovered_source_artifact(payload, artifact,
                            payload.get("result", {}).get("preparation") or {}, proof, canonical_verified=True)
                        return self.store.save_delivery(payload, delivery_id, payload, {"accepted": True, "historical": True})
                    expected = historical["payload"]["continuation"]["video_id"]
                    supplied = payload.get("result", {}).get("video_id")
                    if (proof.get("source_key") != historical["source_key"] or proof.get("publish_id") != expected
                            or (supplied and supplied != expected)
                            or not (observed.get("published") or observed.get("dispatch_completed"))):
                        raise DispatchError("historical_receipt_requires_reconciliation")
                    # The original generation's terminal outcome is already in
                    # the native ledger. ACK delivery without touching its successor.
                    return self.store.save_delivery(payload, delivery_id, payload, {"accepted": True, "historical": True})
        def accept(response):
            return self.store.save_delivery(payload, delivery_id, payload, response)
        if action == "nodes/register":
            return self.store.register_node(node_id, payload.get("capabilities", []), payload.get("metrics", payload.get("inventory", {})))
        if action in ("workers/heartbeat", "workers/drain"):
            return self.store.worker_heartbeat(node_id, payload.get("worker_id"), payload.get("stage"), payload.get("pid"), action.endswith("drain") or payload.get("draining", False), payload.get("observation"))
        if action == "jobs/claim":
            response = self.store.claim(node_id, payload.get("worker_id"), payload.get("stage"))
            job = response["job"]
            if job and payload.get("reserve_separately") is True:
                # Hand the identity to the worker before potentially slow native
                # selection. Its independent heartbeat now protects this lease.
                return {"job": {**job, "reservation_pending": True}}
            return self.reserve_job(job) if job else response
        if action == "jobs/reserve":
            self.store.heartbeat(payload, "selection")
            job = self.store.get_job(payload["job_id"])
            job["claim_token"] = payload["claim_token"]
            return self.reserve_job(job)
        if action == "jobs/heartbeat":
            response = self.store.heartbeat(payload, payload.get("phase"), payload.get("metrics"))
            if node_id == "cos-cloud":
                job = self.store.get_job(payload["job_id"])
                if job["channel"] == "fb" and job["payload"].get("kind") == "fb_prepare":
                    self.registry._adapter(job).driver.call("renew", {"job":job, "claim":payload})
            return response
        if action == "jobs/begin-operation":
            from .credentials import seal_credentials
            if hashlib.sha256(dumps(payload.get("details", {})).encode()).hexdigest() != payload.get("request_sha256"):
                raise DispatchError("operation_fingerprint_invalid", status=400)
            binding = self.store.begin_operation(payload, payload)
            job = self.store.get_job(payload["job_id"])
            try:
                issued = self.registry.begin_operation(job, payload, payload)
                if issued.get("credentials_exhausted"):
                    return {"accepted": False, "credentials_exhausted": True}
                if job["channel"] == "fb":
                    # Credential lookup may outlive the central lease. An old
                    # worker must never receive fresh authorization afterward.
                    with self.store.transaction() as c:
                        self.store._validate_claim(c, payload)
                credentials = issued.get("credentials", issued)
                envelope = seal_credentials(self.node_key(node_id, auth.get("key_version", 1)), credentials, binding, ttl_seconds=120)
            except Exception as exc:
                # Intent exists: only canonical reconciliation may clear it.
                self.store.fail(payload, getattr(exc, "code", "credential_issue_failed"), unknown=True)
                raise DispatchError(getattr(exc, "code", "credential_issue_failed")) from None
            return {"accepted": True, "credential_envelope": envelope, "binding": binding}
        if action == "jobs/checkpoint":
            job = self.store.validate_receipt_claim(payload)
            method = getattr(self.registry, "checkpoint", None)
            if method is None:
                raise DispatchError("canonical_checkpoint_unavailable", status=503)
            try:
                method(job, payload, payload.get("phase"), payload.get("receipt", {}))
            except Exception as exc:
                code = getattr(exc, "code", "")
                if (job["channel"] != "x" or job["family"] != "queue" or job["stage"] != "prepare"
                        or job.get("external_intent") or payload.get("phase") != "x_preflight"
                        or code not in {"x_random_requires_video", "x_post_auto_template_duration_exceeded"}):
                    raise
                # A native validation error is a business outcome. Commit it in
                # the existing ledger before releasing any central reservation.
                self.store.validate_preparation_rejection(payload)
                before = self.registry.reconcile(job)
                native = before.get("result") or {}
                offer = before.get("next_offer") or {}
                if (native.get("status") not in {"reserved", "failed"}
                        or native.get("unknown_outcome") or native.get("x_post_id")
                        or offer.get("source_key") != job["source_key"]
                        or offer.get("source_attempt_count") != 0 or offer.get("unknown_outcome")
                        or before.get("published") or before.get("dispatch_completed")):
                    raise DispatchError("preparation_rejection_unverified") from None
                failed = {**payload, "error_code": code, "unknown_outcome": False}
                verified = self.registry.fail(job, failed)
                observed = self.registry.reconcile(job)
                proof = observed.get("canonical_receipt", {})
                if (not verified.get("canonical_no_write") or not observed.get("definitive_failure")
                        or proof.get("source_key") != job["source_key"] or proof.get("publish_id")):
                    raise DispatchError("preparation_rejection_unverified") from None
                self.store.reject_preparation_checkpoint(payload, payload, code, canonical_verified=True)
                # Existing nodes abort on this first 422. Their durable retry
                # receives the stored ACK and can deliver the following fail.
                raise DispatchError(code, status=422) from None
            if job["channel"] == "fb":
                self.observe_fb(job, self.registry.reconcile(job))
            return accept(self.store.checkpoint(payload, payload.get("checkpoint_id"), payload.get("phase"), payload.get("receipt", {}), canonical_verified=True))
        if action == "jobs/complete":
            job = self.store.validate_receipt_claim(payload)
            result = payload.get("result", {})
            self.store.record_execution_metrics(payload, payload.get("metrics", {}))
            self.store.record_cooldown(payload, result)
            verified = self.registry.complete(job, result, payload)
            self.observe_fb(job, verified)
            proof = verified.get("canonical_receipt", {})
            if verified.get("metadata_only"):
                return accept(self.store.skip(payload, proof, canonical_verified=True))
            if proof.get("publish_id") and (verified.get("published") or proof.get("video_published")):
                self.store.record_publication(job["id"], proof, canonical_verified=True)
            if verified.get("definitive_failure"):
                return accept(self.store.fail(payload, "canonical_execution_failed", canonical_no_write=True))
            if job["stage"] == "publish" and not (verified.get("published") or verified.get("dispatch_completed")):
                # Submitted/processing is not a confirmed target publication.
                return accept(self.store.fail(payload, "canonical_publication_pending", unknown=True))
            canonical = dict(result)
            canonical["_delivery_sha256"] = hashlib.sha256(dumps(payload).encode()).hexdigest()
            canonical["dispatch_completed"] = bool(verified.get("dispatch_completed"))
            canonical["published"] = bool(verified.get("published"))
            canonical["canonical_receipt"] = dumps(verified.get("canonical_receipt", {}))
            canonical["phase_metrics"] = {k[:-8]: v for k, v in payload.get("metrics", {}).items() if k.endswith("_seconds")}
            response = self.store.complete(payload, payload.get("receipt_id"), canonical, canonical_verified=True)
            if verified.get("continuation"):
                # Publish the next claim and the previous callback ACK together.
                # A crash cannot advance generation while losing its old ACK.
                self.store.rearm_schedule(payload, verified["continuation"], (delivery_id, payload, response))
            if verified.get("next_offer") and job["stage"] == "prepare":
                self.store.offer(verified["next_offer"])
            return accept(response)
        if action == "jobs/fail":
            repeated = self.store.acknowledge_failed_without_intent(payload, delivery_id, payload)
            if repeated:
                return repeated
            job = self.store.validate_receipt_claim(payload)
            # Repeat sanitization at the authority boundary. Node-supplied HTTP
            # status is never trusted independently of the normalized message.
            failure = failure_fields(payload.get("error_message"))
            safe_payload = {key: value for key, value in payload.items()
                            if key not in ("error_message", "upstream_http_status")}
            safe_payload.update(failure)
            self.store.record_execution_metrics(payload, payload.get("metrics", {}))
            self.store.record_cooldown(payload, payload)
            native_fail = getattr(self.registry, "fail", None)
            verified = native_fail(job, safe_payload) if native_fail else {}
            observed = self.registry.reconcile(job)
            self.observe_fb(job, observed)
            proof = observed.get("canonical_receipt", {})
            if observed.get("metadata_only"):
                return accept(self.store.skip(payload, proof, canonical_verified=True))
            if proof.get("publish_id") and (observed.get("published") or proof.get("video_published")):
                self.store.record_publication(job["id"], proof, canonical_verified=True)
            if verified.get("canonical_terminal"):
                reconciled = self.registry.reconcile(job)
                self.store.fail(payload, "canonical_receipt_reconciliation", message=failure.get("error_message", ""), unknown=True)
                response = self.store.reconcile_native(job["id"], reconciled)
                if reconciled.get("continuation"):
                    self.store.rearm_schedule(payload, reconciled["continuation"], (delivery_id,payload,response))
                return accept(response)
            return accept(self.store.fail(payload, payload.get("error_code", "execution_failed"), message=failure.get("error_message", ""), unknown=payload.get("unknown_outcome", False), canonical_no_write=verified.get("canonical_no_write", False)))
        raise DispatchError("not_found", status=404)


def handler_type(coordinator):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def reply(self, status, value):
            body = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass  # The durable callback can be delivered again with its ID.

        def do_GET(self):
            self.reply(200, {"ok": True, "service": "pipeline-dispatch", "cos_prepare": True,
                            "listener_port": self.server.server_port}) if self.path == "/health" else self.reply(404, {"code": "not_found"})

        def do_PUT(self):
            if self.path == "/api/pipeline-monitor/cos-capacity":
                from .cloud_admin import save_capacity
                status, response = save_capacity(self, coordinator.store)
                self.reply(status, response)
                return
            self.do_POST()

        def do_POST(self):
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= 8 * 1024 * 1024:
                    raise DispatchError("request_size_invalid", status=413)
                payload = json.loads(self.rfile.read(length))
                if not isinstance(payload, dict):
                    raise DispatchError("request_invalid", status=400)
                token = self.headers.get("Authorization", "").removeprefix("Bearer ")
                if self.path == "/internal/pipeline/nodes/enroll":
                    enrolled = coordinator.store.consume_enrollment(token, payload.get("node_id"))
                    enrolled["node_token"] = enrolled.pop("token")
                    enrolled["seal_key"] = coordinator.node_key(enrolled["node_id"], enrolled["key_version"])
                    enrolled["coordinator_url"] = payload.get("coordinator_url", "")
                    self.reply(200, enrolled)
                    return
                auth = coordinator.authenticate(token)
                self.reply(200, coordinator.route(self.path, payload, auth))
            except DispatchError as exc:
                self.reply(exc.status, {"ok": False, "code": exc.code})
            except (ValueError, TypeError, KeyError):
                self.reply(400, {"ok": False, "code": "request_invalid"})
            except Exception as exc:
                # Preserve a useful stack without exception text, local values,
                # request bodies, headers, or credential-bearing source lines.
                import logging
                import traceback
                frames = traceback.extract_tb(exc.__traceback__)
                stack = ' > '.join('%s:%s:%s' % (Path(f.filename).name, f.lineno, f.name)
                                   for f in frames[-12:])
                logging.getLogger(__name__).error('coordinator_operation_failed type=%s stack=%s',
                                                  type(exc).__name__, stack)
                self.reply(503, {"ok": False, "code": "coordinator_operation_failed"})
    return Handler


def build_registry(config):
    from .adapters import AdapterRegistry, RemoteCanonicalDriver
    drivers = {}
    for item in config.get("drivers", []):
        token = os.environ.get(item["token_env"], "")
        if len(token) < 32:
            raise ValueError("canonical driver token missing")
        driver = RemoteCanonicalDriver(item["port"], item["prefix"], token, control_only=item.get("control_only", False))
        for family in item["families"]:
            drivers[(item["channel"], family)] = driver
    policy = config.get("preparation_policy", {})
    if not isinstance(policy, dict) or (("tt", "auto") in drivers and "tt_auto_prepare_ahead_seconds" not in policy):
        raise ValueError("explicit TT auto preparation policy required")
    return AdapterRegistry.from_paths(config.get("paths", {}), drivers, preparation_policy=policy)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", required=True)
    parser.add_argument("--standby-port", type=int, help="serve HTTP without starting a collector")
    args = parser.parse_args()
    config = json.loads(Path(args.config).read_text())
    store = DispatchStore(config["db_path"], capability_exclusions=config.get("node_capability_exclusions"))
    from .owners import OwnerResolver
    coordinator = Coordinator(store, build_registry(config), internal_token=os.environ.get("PIPELINE_DISPATCH_INTERNAL_TOKEN", ""), master_key=os.environ.get("PIPELINE_DISPATCH_MASTER_KEY", ""), owner_resolver=OwnerResolver(config.get("paths", {}).get("youtube")))
    server = ThreadingHTTPServer(("127.0.0.1", int(args.standby_port or config.get("port", 18846))), handler_type(coordinator))
    server.daemon_threads = False
    def stop(*_):
        coordinator.stopping.set()
        threading.Thread(target=server.shutdown, daemon=True).start()
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    thread = threading.Thread(target=coordinator.run_collector, daemon=True)
    media_thread = threading.Thread(target=coordinator.run_media_dispatch, daemon=True)
    reconcile_thread = threading.Thread(target=coordinator.run_reconciler, daemon=True)
    fb_receipts = threading.Thread(target=coordinator.run_fb_receipts, daemon=True, name="fb-receipts")
    if not args.standby_port:
        from .monitor_refresh import ScheduledSnapshots
        from .monitor_sources import MonitorSources
        from .views import _query_snapshot
        store.monitor_sources = MonitorSources(config.get("paths", {}))
        store.monitor_snapshots = ScheduledSnapshots(store, _query_snapshot)
        store.monitor_snapshots.start(coordinator.stopping)
        coordinator._reconcile_due = threading.Event()
        reconcile_thread.start()
        fb_receipts.start()
        thread.start()
        media_thread.start()
    try:
        server.serve_forever()
    finally:
        coordinator.stopping.set()
        if thread.is_alive():
            thread.join()
        if media_thread.is_alive():
            media_thread.join()
        if fb_receipts.is_alive():
            fb_receipts.join()
        if reconcile_thread.is_alive():
            reconcile_thread.join()
        if not args.standby_port:
            store.monitor_snapshots.join()
        server.server_close()


if __name__ == "__main__":
    main()
