import json
import time
import unittest
from unittest.mock import patch

from features.story_copy import generator, provider_gate, store, worker
from . import test_story_copy as fixtures


class ProviderModelRetryTests(unittest.TestCase):
    task = fixtures.CaptionTests.task
    item = fixtures.CaptionTests.item

    def setUp(self):
        fixtures.CaptionTests.setUp(self)
        clock = patch.object(time, "time", return_value=time.time())
        self.clock = clock.start()
        self.addCleanup(clock.stop)
        jitter = patch.object(provider_gate.random, "uniform", return_value=0)
        jitter.start()
        self.addCleanup(jitter.stop)

    def limited(self, rows, emit, usage, *, model=None):
        usage["model"] = model or "gpt-6.1-sol"
        raise generator.ProviderError("codex_generation_failed", {"httpStatusCode": 429})

    def expired(self, c):
        self.clock.return_value = c.execute("SELECT until_at FROM provider_backoff").fetchone()[0] + 1

    def test_429_choice_survives_restart_and_excludes_completed_and_finalized(self):
        tasks = [self.task(i, "fa") for i in (1, 2, 3)]
        with store.connection() as c:
            for t in tasks:
                store.enqueue(c, t)
            c.commit()
            original = c.execute("SELECT payload FROM jobs WHERE key=?", (tasks[2]["key"],)).fetchone()[0]
            first, rows = store.claim(c)

            def partial(request, emit, usage):
                emit(self.item(tasks[0]))
                c.execute("UPDATE jobs SET state='legacy',final='frozen' WHERE key=?", (tasks[1]["key"],))
                c.commit()
                self.limited(request, emit, usage)

            worker.generate_batch(c, first, rows, partial)
            self.assertEqual([r[0] for r in c.execute("SELECT key FROM provider_model_retries")], [tasks[2]["key"]])
            event = json.loads(c.execute("SELECT reason FROM batches WHERE id=?", (first,)).fetchone()[0])[0]
            self.assertEqual(event["fallback"]["outcome"], "queued_after_cooldown")
            self.assertFalse(store.claim(c)[1])
            self.assertEqual(c.execute("SELECT count(*) FROM retries").fetchone()[0], 0)
            self.expired(c)
        store.initialize()
        with store.connection() as c:
            worker.restore(c)
            second, rows = store.claim(c)
            calls = []

            def recovered(request, emit, usage, *, model=None):
                calls.append((model, [t["key"] for t in request]))
                usage["model"] = model
                emit(self.item(request[0]))

            worker.generate_batch(c, second, rows, recovered)
            self.assertEqual(calls, [("gpt-6-sol", [tasks[2]["key"]])])
            audit = dict(c.execute("SELECT * FROM provider_model_retries").fetchone())
            self.assertEqual((audit["origin_batch"], audit["source_model"], audit["attempts"], audit["last_batch"],
                              audit["observed_model"], audit["last_outcome"]),
                             (first, "gpt-6.1-sol", 1, second, "gpt-6-sol", "completed"))
            self.assertEqual(c.execute("SELECT payload FROM jobs WHERE key=?", (tasks[2]["key"],)).fetchone()[0], original)
            self.assertEqual(c.execute("SELECT final FROM jobs WHERE key=?", (tasks[1]["key"],)).fetchone()[0], "frozen")
            self.assertEqual(c.execute("SELECT count(*) FROM jobs WHERE state='ready'").fetchone()[0], 2)
            self.assertEqual(c.execute("SELECT count(*) FROM alerts").fetchone()[0], 0)

    def test_backup_429_keeps_selected_model_and_cooldown_without_recursive_switch(self):
        with store.connection() as c:
            store.enqueue(c, self.task(1))
            c.commit()
            first, rows = store.claim(c)
            worker.generate_batch(c, first, rows, self.limited)
            self.expired(c)
            second, rows = store.claim(c)
            worker.generate_batch(c, second, rows, self.limited)
            self.assertEqual(c.execute("SELECT calls FROM batches WHERE id=?", (second,)).fetchone()[0], 1)
            self.assertEqual(c.execute("SELECT attempts,last_outcome,observed_model FROM provider_model_retries").fetchone()[:],
                             (1, "failed", "gpt-6-sol"))
            self.assertFalse(store.claim(c)[1])
            self.assertEqual(c.execute("SELECT count(*) FROM retries").fetchone()[0], 0)
            self.expired(c)
            third, rows = store.claim(c)

            def success(request, emit, usage, *, model=None):
                self.assertEqual(model, "gpt-6-sol")
                usage["model"] = model
                emit(self.item(request[0]))

            worker.generate_batch(c, third, rows, success)
            self.assertEqual(c.execute("SELECT attempts,last_outcome FROM provider_model_retries").fetchone()[:], (2, "completed"))
            self.assertEqual(c.execute("SELECT state FROM jobs").fetchone()[0], "ready")

    def test_local_gate_wait_preserves_model_and_does_not_count_attempt(self):
        with store.connection() as c:
            store.enqueue(c, self.task(1))
            c.commit()
            first, rows = store.claim(c)
            worker.generate_batch(c, first, rows, self.limited)
            self.expired(c)
            second, rows = store.claim(c)

            def busy(*args, model=None):
                self.assertEqual(model, "gpt-6-sol")
                raise provider_gate.Deferred(time.time() + 1, "busy")

            worker.generate_batch(c, second, rows, busy)
            self.assertEqual(c.execute("SELECT model,attempts FROM provider_model_retries").fetchone()[:], ("gpt-6-sol", 0))
            self.assertEqual(c.execute("SELECT calls FROM batches WHERE id=?", (second,)).fetchone()[0], 0)
            self.assertEqual(c.execute("SELECT state FROM jobs").fetchone()[0], "pending")

    def test_same_story_fresh_jobs_keep_primary_and_do_not_mix_request_models(self):
        with store.connection() as c:
            old, fresh = self.task(1), self.task(2)
            store.enqueue(c, old)
            c.commit()
            first, rows = store.claim(c)
            worker.generate_batch(c, first, rows, self.limited)
            self.expired(c)
            # Another successful probe may clear the compatibility row before
            # a mixed fresh/retry claim. The per-task model choice must survive.
            c.execute("DELETE FROM provider_backoff")
            store.enqueue(c, fresh)
            c.commit()
            second, rows = store.claim(c)
            calls = []

            def success(request, emit, usage, *, model=None):
                calls.append((model, [t["key"] for t in request]))
                usage["model"] = model or "gpt-6.1-sol"
                for t in request:
                    emit(self.item(t))

            worker.generate_batch(c, second, rows, success)
            self.assertCountEqual(calls, [("gpt-6-sol", [old["key"]]), (None, [fresh["key"]])])
            self.assertEqual(c.execute("SELECT count(*) FROM jobs WHERE state='ready'").fetchone()[0], 2)

    def test_primary_already_is_backup_does_not_schedule_same_model_as_switch(self):
        with store.connection() as c:
            store.enqueue(c, self.task(1))
            c.commit()
            first, rows = store.claim(c)
            worker.generate_batch(c, first, rows,
                                  lambda request, emit, usage: self.limited(request, emit, usage, model="gpt-6-sol"))
            self.assertEqual(c.execute("SELECT count(*) FROM provider_model_retries").fetchone()[0], 0)
            self.assertEqual(c.execute("SELECT calls FROM batches").fetchone()[0], 1)
            self.assertTrue(c.execute("SELECT 1 FROM provider_backoff").fetchone())

    def test_native_final_receipt_before_backup_prevents_any_second_model_call(self):
        task = dict(self.task(1, "fa"), key="fb:auto:1")
        with store.connection() as c:
            store.enqueue(c, task)
            c.commit()
            first, rows = store.claim(c)
            worker.generate_batch(c, first, rows, self.limited)
            self.expired(c)
            second, rows = store.claim(c)
            with store.connection(self.fb) as native:
                native.execute("INSERT INTO story_copy_receipt VALUES(?,'fb','legacy','not_ready_at_publish','frozen','',NULL,?)",
                               (task["key"], time.time()))
            worker.generate_batch(c, second, rows, lambda *args, **kwargs: self.fail("native final must win"))
            worker.sync_receipts(c)
            self.assertEqual(c.execute("SELECT state,final FROM jobs").fetchone()[:], ("legacy", "frozen"))
            self.assertEqual(c.execute("SELECT attempts FROM provider_model_retries").fetchone()[0], 0)

    def test_transport_gate_honors_429_cooldown_then_receives_explicit_backup_model(self):
        task = self.task(1)
        models = []

        def transport(instructions, request, emit, usage, *, model=None, permit):
            models.append(model)
            usage["model"] = model or "gpt-6.1-sol"
            if model is None:
                raise generator.ProviderError("codex_generation_failed", {"httpStatusCode": 429, "retryAfterSeconds": 75})
            self.assertIn("story_focus", json.loads(request)["tasks"][0])
            emit(dict(self.item(task), focus_check="on_focus"))

        with store.connection() as c, patch.object(generator, "_run_request", side_effect=transport):
            store.enqueue(c, task)
            c.commit()
            first, rows = store.claim(c)
            worker.generate_batch(c, first, rows)
            self.assertFalse(store.claim(c)[1])
            self.expired(c)
            second, rows = store.claim(c)
            worker.generate_batch(c, second, rows)
            self.assertEqual(models, [None, "gpt-6-sol"])
            self.assertEqual(c.execute("SELECT state FROM jobs").fetchone()[0], "ready")
            gate = provider_gate.snapshot(store.ROOT / "work")
            self.assertEqual((gate["started"], gate["completed"], gate["rate_limited"]), (2, 1, 1))
