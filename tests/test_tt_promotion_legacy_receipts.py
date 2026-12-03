import hashlib
import importlib.util
import json
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

PATH = Path(__file__).resolve().parents[1] / "ops/tt-promotion/legacy_recovery.py"
spec = importlib.util.spec_from_file_location("legacy_recovery", PATH)
legacy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(legacy)


class RecoveryTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.args = SimpleNamespace(native=self.root / "native.db", routes=self.root / "routes.db",
                                    dispatch=self.root / "dispatch.db", node=self.root / "node.db",
                                    refresh=False, include_native=True, limit=50)
        self.audit = legacy.audit_db(self.root / "audit")
        self.addCleanup(self.audit.close)
        databases = (
            (self.args.native, """
             CREATE TABLE tt_auto_task(id INTEGER PRIMARY KEY,run_id,account_id,gpu_job_id,material_id,content_id,
              publish_id,status,claim_phase,claim_worker DEFAULT '',claim_token DEFAULT '',lease_expires_at_utc DEFAULT '',
              unknown_outcome,error_code,error_message DEFAULT '',next_attempt_at_utc DEFAULT '',updated_at DEFAULT '',
              finished_at_utc DEFAULT '',published_at_utc DEFAULT '',publish_url DEFAULT '',caption);
             CREATE TABLE tt_auto_run(id INTEGER PRIMARY KEY,status,updated_at DEFAULT '',finished_at_utc DEFAULT '');
             CREATE TABLE tt_auto_material_ledger(task_id INTEGER PRIMARY KEY,run_id,material_id,last_task_status,updated_at DEFAULT '');
             CREATE TABLE tt_auto_event(id INTEGER PRIMARY KEY,run_id,task_id,event_type,from_status,to_status,message,details_json,created_at);
             CREATE TABLE pipeline_tt_operation(operation_id,source_key,stage,generation,operation,request_sha256,checkpoint_json);
             INSERT INTO tt_auto_task(id,run_id,account_id,gpu_job_id,material_id,content_id,publish_id,status,claim_phase,
                 unknown_outcome,error_code,caption) VALUES(1,1,'12','gpu-1','100','D','pid','reconciling','reconcile',0,'','【AB12】');
             INSERT INTO tt_auto_run(id,status) VALUES(1,'running');
             INSERT INTO tt_auto_material_ledger(task_id,run_id,material_id,last_task_status) VALUES(1,1,'100','reconciling');
             """),
            (self.args.routes, """
             CREATE TABLE tt_post_code_route(queue_id INTEGER PRIMARY KEY,code,content_id,state,published_at DEFAULT '',updated_at DEFAULT '');
             INSERT INTO tt_post_code_route(queue_id,code,content_id,state) VALUES(7000000000000000001,'AB12','D','publishing');
             """),
            (self.args.dispatch, """
             CREATE TABLE pipeline_job(id INTEGER PRIMARY KEY,source_key,source_id,stage,channel,family,generation,status,
              error_code,claim_hash DEFAULT '',lease_expires_at DEFAULT '',node_id,owner_user_id DEFAULT 'owner',owner_tenant_key DEFAULT 'tenant',
              required_module DEFAULT 'module',canonical_receipt DEFAULT '',error_message DEFAULT '',updated_at DEFAULT '',finished_at DEFAULT '',source_status);
             CREATE TABLE pipeline_event(id INTEGER PRIMARY KEY,job_id,event_type,details_json,created_at);
             CREATE TABLE pipeline_publication(source_key TEXT PRIMARY KEY,job_id,channel,owner_user_id,owner_tenant_key,required_module,node_id,publish_id,published_at,proof_json);
             CREATE TABLE pipeline_resource(resource_key TEXT PRIMARY KEY,job_id,generation);
             CREATE TABLE pipeline_legacy_resource(resource_key,job_id);
             CREATE TABLE pipeline_operation(job_id,operation_id,operation,generation,request_sha256);
             CREATE TABLE pipeline_delivery(job_id,delivery_id,generation,request_sha256);
             INSERT INTO pipeline_job(id,source_key,source_id,stage,channel,family,generation,status,error_code,node_id) VALUES(7,'tt:auto:1','1','publish','tt','auto',2,'unknown','','cpu-main');
             INSERT INTO pipeline_resource VALUES('task:tt:auto:1',7,2),('unrelated',8,3);
             INSERT INTO pipeline_legacy_resource VALUES('task:tt:auto:1',7);
             """),
            (self.args.node, "CREATE TABLE receipt_outbox(id TEXT PRIMARY KEY,route,payload,acked_at);"))
        for path, ddl in databases:
            with closing(sqlite3.connect(path)) as db, db:
                db.executescript(ddl)
        self.fact = dict(target="published", basis="platform_status", status="PUBLISH_COMPLETE", log_id="proof",
                         published_at="2026-11-06T01:02:03+00:00", publish_url="https://www.tiktok.com/@test/video/12345678")

    def sql(self, path, sql, params=()):
        with closing(sqlite3.connect(path)) as c, c:
            return c.execute(sql, params).fetchall()

    def make_plan(self):
        with patch.object(legacy, "official", return_value=self.fact):
            return legacy.plan(self.args, self.audit, lambda: object())

    def test_bound_receipt_converges_all_ledgers_idempotently(self):
        self.assertEqual(self.make_plan(), {"published": 1})
        self.assertEqual(legacy.apply(self.args, self.audit), {"published": 1})
        self.assertEqual(self.sql(self.args.native, "select status,publish_id,published_at_utc from tt_auto_task"),
                         [("published", "pid", self.fact["published_at"])])
        self.assertEqual(self.sql(self.args.native, "select last_task_status from tt_auto_material_ledger"), [("published",)])
        self.assertEqual(self.sql(self.args.native, "select status from tt_auto_run"), [("completed",)])
        self.assertEqual(self.sql(self.args.dispatch, "select status from pipeline_job"), [("published",)])
        self.assertEqual(self.sql(self.args.dispatch, "select resource_key from pipeline_resource"), [("unrelated",)])
        self.assertEqual(self.sql(self.args.routes, "select code,state,published_at from tt_post_code_route"),
                         [("AB12", "published", self.fact["published_at"])])
        # Simulate a power loss after business commits and before marking the audit applied.
        self.audit.execute("update observed set applied_at=NULL")
        self.audit.commit()
        self.assertEqual(legacy.apply(self.args, self.audit), {"published": 1})
        self.assertEqual(self.sql(self.args.native, "select count(*) from tt_auto_event where task_id=1"), [(1,)])
        self.assertEqual(self.sql(self.args.dispatch, "select count(*) from pipeline_publication"), [(1,)])

    def test_new_lease_or_new_generation_cannot_be_settled_using_old_evidence(self):
        self.make_plan()
        self.sql(self.args.native, "update tt_auto_task set claim_token='claimed',lease_expires_at_utc='2099-01-01T00:00:00+00:00'")
        self.assertEqual(legacy.apply(self.args, self.audit), {"deferred": 1})
        self.sql(self.args.native, "update tt_auto_task set claim_token=''")
        self.sql(self.args.dispatch, "update pipeline_job set generation=3")
        self.assertEqual(legacy.apply(self.args, self.audit), {"deferred": 1})
        self.assertEqual(self.sql(self.args.native, "select status from tt_auto_task"), [("reconciling",)])

    def test_unknown_init_requires_hash_bound_ack_proving_no_write(self):
        failure = "tt_account_source_unavailable"
        self.sql(self.args.native, "update tt_auto_task set status='unknown',publish_id='',error_code=?", (failure,))
        self.sql(self.args.native, "insert into pipeline_tt_operation values('op','tt:auto:1','publish',2,'tt_initialize_video','req','')")
        self.sql(self.args.dispatch, "update pipeline_job set error_code=?", (failure,))
        self.sql(self.args.dispatch, "insert into pipeline_operation values(7,'op','tt_initialize_video',2,'req')")
        receipt = dict(unknown_outcome=False, job_id=7, generation=2, node_id="cpu-main", error_code=failure, receipt_id="receipt")
        raw = legacy.encode(receipt)
        self.sql(self.args.dispatch, "insert into pipeline_delivery values(7,'receipt',2,?)", (hashlib.sha256(raw.encode()).hexdigest(),))
        self.sql(self.args.node, "insert into receipt_outbox values('receipt','jobs/fail',?,1)", (raw.replace("false", "true"),))
        self.assertEqual(legacy.plan(self.args, self.audit), {"unresolved_init": 1})
        self.assertEqual(legacy.apply(self.args, self.audit), {})
        uncertain = raw.replace("false", "true")
        self.sql(self.args.dispatch, "update pipeline_delivery set request_sha256=?", (hashlib.sha256(uncertain.encode()).hexdigest(),))
        self.args.refresh = True
        self.assertEqual(legacy.plan(self.args, self.audit), {"unresolved_init": 1})
        self.sql(self.args.dispatch, "update pipeline_delivery set request_sha256=?", (hashlib.sha256(raw.encode()).hexdigest(),))
        self.sql(self.args.node, "update receipt_outbox set payload=?", (raw,))
        self.args.refresh = True
        self.assertEqual(legacy.plan(self.args, self.audit), {"failed": 1})
        self.assertEqual(legacy.apply(self.args, self.audit), {"failed": 1})
        self.assertEqual(self.sql(self.args.native, "select status,unknown_outcome from tt_auto_task"), [("failed", 0)])
        self.assertEqual(self.sql(self.args.dispatch, "select count(*) from pipeline_publication"), [(0,)])
        self.assertEqual(self.sql(self.args.routes, "select state from tt_post_code_route"), [("failed",)])

    def test_private_confirmed_video_keeps_unknown_original_time(self):
        self.fact.pop("published_at")
        self.fact.pop("publish_url")
        self.make_plan()
        self.assertEqual(legacy.apply(self.args, self.audit), {"published": 1})
        self.assertEqual(self.sql(self.args.native, "select status,published_at_utc from tt_auto_task"), [("published", "")])

    def test_route_conflict_is_local_and_preserves_task(self):
        self.make_plan()
        self.sql(self.args.routes, "update tt_post_code_route set content_id='OTHER'")
        self.assertEqual(legacy.apply(self.args, self.audit), {"deferred": 1})
        self.assertEqual(self.sql(self.args.native, "select status from tt_auto_task"), [("reconciling",)])

    def test_native_commit_without_coordinator_commit_converges_on_retry(self):
        self.make_plan()
        self.sql(self.args.native, "update tt_auto_task set status='published',publish_url=?", (self.fact["publish_url"],))
        self.assertEqual(legacy.apply(self.args, self.audit), {"published": 1})
        self.assertEqual(self.sql(self.args.dispatch, "select status from pipeline_job"), [("published",)])
        self.assertEqual(self.sql(self.args.dispatch, "select publish_id from pipeline_publication"), [("pid",)])
        self.assertEqual(self.sql(self.args.routes, "select state from tt_post_code_route"), [("published",)])

    def test_enrichment_read_limit_preserves_proven_publication_and_retries(self):
        detailed = dict(self.fact)
        self.fact.pop("published_at")
        self.fact.pop("publish_url")
        self.make_plan()
        self.assertEqual(legacy.apply(self.args, self.audit), {"published": 1})
        self.audit.execute("update observed set next_at=0")
        self.audit.commit()
        with patch.object(legacy, "official", side_effect=ValueError("TikTok readback: rate_limit_exceeded")):
            self.assertEqual(legacy.plan(self.args, self.audit, lambda: object()), {"original_video_metadata_pending": 1})
        observed = self.audit.execute("select fact,applied_at,next_at,last_error from observed").fetchone()
        self.assertTrue(observed["applied_at"])
        self.assertGreater(observed["next_at"], 0)
        self.assertEqual(json.loads(observed["fact"])["target"], "published")
        self.assertIn("rate_limit_exceeded", observed["last_error"])
        self.audit.execute("update observed set next_at=0")
        self.audit.commit()
        with patch.object(legacy, "official", return_value=detailed):
            self.assertEqual(legacy.plan(self.args, self.audit, lambda: object()), {"published": 1})
        self.assertEqual(legacy.apply(self.args, self.audit), {"published": 1})
        self.assertEqual(self.sql(self.args.native, "select publish_url from tt_auto_task"), [(detailed["publish_url"],)])


if __name__ == "__main__":
    unittest.main()
