import concurrent.futures
import copy
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import types
import unittest
from unittest.mock import patch

from common import CosUploader
from store import ApiError, Store
import test_image_api as legacy_tests
from api import handler_class
from http.server import ThreadingHTTPServer


def source_payload(ids=("a", "b")):
    return {"request_id": "original", "items": [{"prompt": "original prompt", "image_urls": [
        dict({"image_url": "https://example.com/old.png", "title": "old title"}, **({"image_id": i} if i is not None else {}))
        for i in ids]}]}


def retry_payload(task_id, images=None, request_id="retry-1"):
    return {"task_id": task_id, "request_id": request_id, "items": [{"prompt": "new prompt", "image_urls": images or [
        {"image_url": "https://example.com/new.png", "title": "new title", "image_id": "a"}]}]}


class RetryStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.temp.name) / "state.sqlite3")
        self.store.initialize()

    def tearDown(self):
        self.temp.cleanup()

    def batch(self, ids=("a", "b"), states=("succeeded", "failed")):
        payload = source_payload(ids)
        task, _ = self.store.submit("owner", payload)
        claimed = []
        for state in states:
            row, _ = self.store.next_image()
            self.store.update(row, state, state, cos_url="https://cos/old-%s.png" % row["ordinal"] if state == "succeeded" else None,
                              error={"code": "generation_failed", "message": "old error"} if state == "failed" else None)
            claimed.append(row)
        return task, payload, claimed

    def test_success_and_failure_can_both_retry_and_preserve_history(self):
        task, original, old_claims = self.batch()
        self.assertTrue(self.store.query("owner", task)["done"])
        before = self.store.query("owner", task)["results"]
        payload = retry_payload(task, [{"image_url": "https://example.com/new.png", "title": "new " + image_id, "image_id": image_id} for image_id in ("a", "b")])
        response, status = self.store.retry("owner", payload)
        self.assertEqual((status, response["done"], response["status"], response["completed"], response["total"]), (202, False, "queued", 0, 2))
        self.assertIsNone(response["results"])
        self.assertEqual(len(response["accepted"]), 2)
        with self.store.connect() as db:
            snapshots = [json.loads(row[0]) for row in db.execute("SELECT detail FROM events WHERE event='retry_requested' ORDER BY ordinal")]
        self.assertEqual([s["previous"]["state"] for s in snapshots], ["succeeded", "failed"])
        self.assertEqual(snapshots[0]["previous"]["cos_url"], before[0]["cos_url"])
        first, fresh = self.store.next_image()
        self.assertTrue(fresh)
        self.assertEqual((first["generation"], first["image_url"], first["prompt"]), (1, "https://example.com/new.png", "图片标题：new a\n\n生图提示词：new prompt"))
        self.assertNotEqual(first["attempt_id"], old_claims[0]["attempt_id"])
        with self.assertRaises(RuntimeError):
            self.store.update(old_claims[0], "succeeded", "succeeded", cos_url="https://cos/stale.png")
        self.store.update(first, "failed", "failed", error={"code": "generation_failed", "message": "new failure"})
        second, _ = self.store.next_image()
        self.store.update(second, "succeeded", "succeeded", cos_url="https://cos/new.png")
        final = self.store.query("owner", task)
        self.assertEqual((final["done"], final["status"], final["succeeded"], final["failed"]), (True, "partial_failed", 1, 1))
        self.assertIsNone(final["results"][0]["cos_url"])
        self.assertEqual(final["results"][1]["cos_url"], "https://cos/new.png")
        self.assertEqual(self.store.submit("owner", original), (task, False))

    def test_subset_resets_only_selected_image(self):
        task, _, _ = self.batch()
        before = self.store.query("owner", task)["results"][1]
        response, _ = self.store.retry("owner", retry_payload(task))
        self.assertEqual((response["total"], response["completed"], response["succeeded"], response["failed"], response["status"]), (2, 1, 0, 1, "running"))
        row, _ = self.store.next_image()
        self.store.update(row, "succeeded", "succeeded", cos_url="https://cos/new.png")
        self.assertEqual(self.store.query("owner", task)["results"][1], before)

    def test_parallel_replay_only_resets_once_even_after_completion(self):
        task, _, _ = self.batch()
        payload = retry_payload(task)
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            responses = list(pool.map(lambda _: self.store.retry("owner", payload), range(12)))
        self.assertEqual(sum(status == 202 for _, status in responses), 1)
        row, _ = self.store.next_image()
        self.store.update(row, "succeeded", "succeeded", cos_url="https://cos/new.png")
        response, status = self.store.retry("owner", payload)
        self.assertEqual((status, response["done"]), (200, True))
        self.assertEqual(self.store.next_image(), (None, False))
        changed = copy.deepcopy(payload)
        changed["items"][0]["prompt"] = "different"
        with self.assertRaises(ApiError) as cm:
            self.store.retry("owner", changed)
        self.assertEqual(cm.exception.http_status, 409)
        payload["request_id"] = "retry-2"
        self.assertEqual(self.store.retry("owner", payload)[1], 202)
        self.assertEqual(self.store.next_image()[0]["generation"], 2)

    def test_busy_image_and_bad_entries_do_not_block_independent_image(self):
        task, _, _ = self.batch(ids=("a", "b", "c"), states=("succeeded",))
        running, _ = self.store.next_image()
        images = [{"image_url": "https://example.com/new.png", "title": "title", "image_id": image_id} for image_id in ("b", "c", "missing", "a", "a")]
        images.insert(0, {"title": "missing URL"})
        response, status = self.store.retry("owner", retry_payload(task, images))
        self.assertEqual(status, 202)
        self.assertEqual([r["image_id"] for r in response["accepted"]], ["a"])
        self.assertEqual([r["error"]["code"] for r in response["skipped"]], ["invalid_request", "image_in_progress", "image_in_progress", "image_not_found", "duplicate_image"])
        same, fresh = self.store.next_image()
        self.assertFalse(fresh)
        self.assertEqual(same["attempt_id"], running["attempt_id"])

    def test_conflicting_parallel_requests_do_not_start_two_generations(self):
        task, _, _ = self.batch()
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda n: self.store.retry("owner", retry_payload(task, request_id="r-" + str(n))), range(2)))
        self.assertEqual(sorted(status for _, status in results), [202, 409])

    def test_id_types_duplicates_and_index_fallback(self):
        ids = ("7", 7, "duplicate", "duplicate", None)
        task, _, _ = self.batch(ids=ids, states=("succeeded",) * len(ids))
        base = {"image_url": "https://example.com/new.png", "title": "title"}
        images = [dict(base, image_id="7"), dict(base, image_id=7), dict(base, image_id="duplicate"),
                  dict(base, image_id="wrong", item_index=0, image_index=2),
                  dict(base, image_id="duplicate", item_index=0, image_index=3),
                  dict(base, image_id=None, item_index=0, image_index=4)]
        response, status = self.store.retry("owner", retry_payload(task, images))
        self.assertEqual(status, 202)
        self.assertEqual([r["image_id"] for r in response["accepted"]], ["7", 7, "duplicate", None])
        self.assertEqual([r["image_index"] for r in response["accepted"]], [0, 1, 3, 4])
        self.assertEqual([r["error"]["code"] for r in response["skipped"]], ["ambiguous_image_id", "image_id_mismatch"])

    def test_no_acceptance_leaves_state_unchanged_and_can_be_retried(self):
        task, _, _ = self.batch(states=())
        before = self.store.query("owner", task)
        response, status = self.store.retry("owner", retry_payload(task))
        self.assertEqual((status, response["error"]["code"]), (409, "no_retry_images"))
        self.assertEqual(self.store.query("owner", task), before)
        row, _ = self.store.next_image()
        self.store.update(row, "succeeded", "succeeded", cos_url="https://cos/old.png")
        self.assertEqual(self.store.retry("owner", retry_payload(task))[1], 202)

    def test_retry_joins_queue_tail_and_reopens_claim(self):
        task, _, _ = self.batch()
        other, _ = self.store.submit("owner", {"items": [{"prompt": "other", "image_urls": ["https://example.com/other.png"]}]})
        self.store.retry("owner", retry_payload(task))
        row, _ = self.store.next_image()
        self.assertEqual(row["task_id"], other)
        self.store.update(row, "succeeded", "succeeded", cos_url="https://cos/other.png")
        retry, _ = self.store.next_image()
        reopened = Store(self.store.path)
        reopened.initialize()
        same, fresh = reopened.next_image()
        self.assertFalse(fresh)
        self.assertEqual((same["generation"], same["attempt_id"]), (1, retry["attempt_id"]))

    def test_owner_and_top_level_validation(self):
        task, _, _ = self.batch()
        payload = retry_payload(task)
        with self.assertRaises(ApiError) as cm:
            self.store.retry("other", payload)
        self.assertEqual(cm.exception.http_status, 404)
        for key, value in [("task_id", "invalid"), ("request_id", " "), ("request_id", None), ("items", []), ("extra", True)]:
            bad = copy.deepcopy(payload)
            bad[key] = value
            with self.subTest(key=key, value=value), self.assertRaises(ApiError) as cm:
                self.store.retry("owner", bad)
            self.assertEqual(cm.exception.http_status, 400)

    def test_old_schema_is_migrated_without_changing_current_rows(self):
        path = Path(self.temp.name) / "old.sqlite3"
        with sqlite3.connect(str(path)) as db:
            db.execute("CREATE TABLE images(task_id TEXT, ordinal INTEGER, item_index INTEGER, image_index INTEGER, image_url TEXT, prompt TEXT, state TEXT DEFAULT 'queued', stage TEXT DEFAULT 'queued', attempt_id TEXT, cos_url TEXT, error_json TEXT, updated_at REAL, PRIMARY KEY(task_id,ordinal))")
        db.close()
        old = Store(path)
        old.initialize()
        task, _ = old.submit("owner", source_payload())
        row, _ = old.next_image()
        self.assertEqual(row["generation"], 0)
        old.initialize()
        self.assertEqual(old.next_image()[0]["attempt_id"], row["attempt_id"])


class RetryHttpTests(unittest.TestCase):
    request = legacy_tests.HttpTests.request

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.temp.name) / "state.sqlite3")
        self.store.initialize()
        config = types.SimpleNamespace(tokens=lambda: ["test-token"], body_limit=1024 * 1024)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), handler_class(config, self.store))
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        self.temp.cleanup()

    def test_retry_route_auth_status_codes_and_query(self):
        base = "/api/image-generation/tasks"
        headers = {"Authorization": "Bearer test-token", "Content-Type": "application/json"}
        code, accepted, _ = self.request("POST", base, json.dumps(source_payload(("a",))), headers)
        task = accepted["task_id"]
        row, _ = self.store.next_image()
        self.store.update(row, "succeeded", "succeeded", cos_url="https://cos/old.png")
        body = json.dumps(retry_payload(task))
        self.assertEqual(self.request("POST", base + "/retry", body)[0], 401)
        code, response, response_headers = self.request("POST", base + "/retry", body, headers)
        self.assertEqual((code, response["task_id"], response["done"]), (202, task, False))
        self.assertEqual(response_headers["Cache-Control"], "no-store")
        self.assertEqual(self.request("POST", base + "/retry", body, headers)[0], 200)
        self.assertFalse(self.request("GET", base + "/" + task, headers=headers)[1]["done"])
        self.assertEqual(self.request("POST", base + "/retry", json.dumps(retry_payload(task, request_id="another")), headers)[0], 409)
        self.assertEqual(self.request("POST", base + "/retry", json.dumps(retry_payload("ig_" + "0" * 32)), headers)[0], 404)


class RetryArtifactTests(unittest.TestCase):
    def test_cos_keys_are_immutable_per_generation(self):
        objects = {}
        class Missing(Exception):
            def get_status_code(self): return 404
        class Client:
            def head_object(self, **kwargs):
                if kwargs["Key"] not in objects: raise Missing()
                data, digest = objects[kwargs["Key"]]
                return {"Content-Length": len(data), "x-cos-meta-sha256": digest}
            def put_object(self, **kwargs):
                self.assertion = kwargs["Key"] not in objects
                objects[kwargs["Key"]] = (kwargs["Body"].read(), kwargs["Metadata"]["x-cos-meta-sha256"])
        uploader = object.__new__(CosUploader)
        uploader.client, uploader.bucket, uploader.prefix, uploader.base = Client(), "bucket", "images", "https://cos.example"
        row = {"task_id": "ig_test", "item_index": 0, "image_index": 0, "generation": 0}
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "image.png"
            path.write_bytes(b"old image")
            old_url = uploader.upload(row, path)
            row["generation"] = 1
            path.write_bytes(b"new image")
            new_url = uploader.upload(row, path)
        self.assertNotEqual(old_url, new_url)
        self.assertTrue(old_url.endswith("ig_test/0000-0000.png"))
        self.assertTrue(new_url.endswith("ig_test/round-000001/0000-0000.png"))
        self.assertEqual(len(objects), 2)
        self.assertIn(b"old image", [value[0] for value in objects.values()])

    @unittest.skipUnless(__import__("os").name == "posix", "worker uses Linux fcntl and pwd")
    def test_retry_work_directory_cannot_reuse_old_checkpoint(self):
        from worker import Worker
        with tempfile.TemporaryDirectory() as temp:
            worker = Worker(types.SimpleNamespace(root=Path(temp)), None)
            row = {"task_id": "ig_test", "ordinal": 0, "generation": 0}
            original = worker.directory(row)
            original.mkdir(parents=True)
            (original / "generated.json").write_text("old checkpoint")
            row["generation"] = 1
            retried = worker.directory(row)
            self.assertEqual(retried, original / "round-000001")
            self.assertFalse((retried / "generated.json").exists())

    @unittest.skipUnless(__import__("os").name == "posix", "worker uses Linux fcntl and pwd")
    def test_worker_really_generates_in_new_round_and_recovery_collects_it(self):
        from worker import Worker
        from common import atomic_json, sha256
        from PIL import Image
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            store = Store(root / "state.sqlite3")
            store.initialize()
            task, _ = store.submit("owner", source_payload(("a",)))
            original, _ = store.next_image()
            store.update(original, "succeeded", "succeeded", cos_url="https://cos/old.png")
            worker = Worker(types.SimpleNamespace(root=root, source_home=root / "source"), store)
            old_dir = worker.directory(original)
            old_dir.mkdir(parents=True)
            (old_dir / "generated.json").write_text("old checkpoint")
            (old_dir / "result.png").write_bytes(b"old image")
            store.retry("owner", retry_payload(task))
            row, fresh = store.next_image()
            def download(url, path):
                self.assertEqual(url, "https://example.com/new.png")
                Image.new("RGB", (16, 16), "blue").save(path, format="PNG")
            def launch(current, directory):
                store.update(current, "generating")
                run = directory / current["attempt_id"]
                generated = run / ".codex/generated_images/new.png"
                generated.parent.mkdir(parents=True)
                Image.new("RGB", (32, 32), "green").save(generated)
                atomic_json(run / "receipt.json", {"ok": True, "generated_path": ".codex/generated_images/new.png"})
            with patch("worker.download_image", side_effect=download), patch.object(worker, "launch", side_effect=launch) as started, patch("worker.unit_state", return_value={"ActiveState": "inactive", "MainPID": "0"}), patch("worker.CosUploader") as uploader:
                uploader.return_value.upload.return_value = "https://cos/round-000001/new.png"
                worker.process(row, fresh)
                started.assert_called_once()
            state = store.query("owner", task)
            self.assertEqual((state["done"], state["status"]), (True, "succeeded"))
            self.assertEqual((old_dir / "result.png").read_bytes(), b"old image")
            self.assertTrue((worker.directory(row) / "generated.json").exists())


@unittest.skipUnless(__import__("os").name == "posix", "release helper operates Linux service paths")
class RetryRollbackTests(unittest.TestCase):
    def test_rollback_keeps_compatible_worker_until_retry_finishes(self):
        import release_retry as release
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            state = root / "state"
            state.mkdir()
            releases = root / "releases"
            old, new = releases / ("a" * 40), releases / ("b" * 40)
            for path in (old, new): (path / "ops/codex-image-api").mkdir(parents=True)
            current = root / "current"
            current.symlink_to(new)
            backup = state / "backups/rollout"
            backup.mkdir(parents=True)
            manifest = backup / "manifest.json"
            manifest.write_text(json.dumps({"release": str(new), "previous_release": str(old), "phase": "activated"}))
            store = Store(state / "state.sqlite3")
            store.initialize()
            task, _ = store.submit("owner", source_payload(("a",)))
            row, _ = store.next_image()
            store.update(row, "succeeded", "succeeded", cos_url="https://cos/original.png")
            store.retry("owner", retry_payload(task))
            with patch.multiple(release, STATE=state, CURRENT=current, RELEASES=releases), patch.object(release, "check_disk"), patch.object(release, "pin_worker") as pin, patch.object(release, "unpin_worker") as unpin, patch.object(release, "running_from", return_value=True), patch.object(release, "api_health"), patch.object(release, "command"), patch.object(release, "restart_worker_without_killing_jobs") as restart:
                release.rollback(manifest)
                self.assertEqual(current.resolve(), old)
                self.assertFalse(store.query("owner", task)["done"])
                pin.assert_called_with(new / "ops/codex-image-api")
                restart.assert_not_called()
                unpin.assert_not_called()
                self.assertEqual(json.loads(manifest.read_text())["phase"], "rollback_draining_retries")
                retried, _ = store.next_image()
                store.update(retried, "succeeded", "succeeded", cos_url="https://cos/new.png")
                release.rollback(manifest)
                restart.assert_called_once_with(old / "ops/codex-image-api")
                self.assertTrue(store.query("owner", task)["done"])
                self.assertEqual(store.query("owner", task)["results"][0]["cos_url"], "https://cos/new.png")
                with store.connect() as db:
                    snapshot = json.loads(db.execute("SELECT detail FROM events WHERE event='retry_requested'").fetchone()[0])
                self.assertEqual(snapshot["previous"]["cos_url"], "https://cos/original.png")


if __name__ == "__main__":
    unittest.main()
