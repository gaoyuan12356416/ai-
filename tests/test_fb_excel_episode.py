"""Exercise exact episode import through frozen tasks without external writes."""
import base64
import ast
import re
from typing import Mapping
import copy
import gc
import io
import json
import tempfile
import unittest
import uuid
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from openpyxl import Workbook
from features.fb_video_publish.core import DomainError, Store
from features.fb_video_publish.excel import HEADERS, read_workbook
from features.fb_video_publish.service import Service
from features.fb_video_publish.sources import SourceRepository
from features.fb_video_publish.links import validate_long_url
from features.fb_video_publish.episode_media import episode_url, _duration

EPISODE = "abcdef0123456789abcdef0123456789"
MISSING = "eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee"


def workbook(rows):
    book = Workbook()
    sheet = book.active
    sheet.append(HEADERS)
    for row in rows:
        sheet.append(row)
    output = io.BytesIO()
    book.save(output)
    book.close()
    return base64.b64encode(output.getvalue()).decode()


def row(mid, page="11", mode="", caption="{name} {url}"):
    return ["Dramawave", page, mode, "", mid, caption, None, ""]


class MySQL:
    schema = "kunlunads_dev"
    blacklist_schema = "ads_setting"

    def __init__(self):
        self.rows = {EPISODE: dict(material_id=EPISODE, app_id="1479", type="2", content_id="drama1",
             drama_name="Example drama", drama_description="Story", language="en", sub_number="2", sub_name="",
             media_url="https://img.tianmai.cn/resource/123/2.mp4", thumbnail_url="")}
        self.calls = []

    def select(self, sql, params):
        self.calls.append((sql, params))
        assert "r.id IN" in sql and "MAX_EXECUTION_TIME(8000)" in sql
        return [copy.deepcopy(self.rows[mid]) for mid in params[:-1] if mid in self.rows]


class EpisodeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(gc.collect)
        self.db = MySQL()
        self.sources = SourceRepository(SimpleNamespace(owner_credential_counts=lambda ids, owner: {pid: 1 for pid in ids}), SimpleNamespace(mysql=self.db))
        pages = {"11": dict(page_id="11", page_name="Test Page", eligible_token_count=1, blocked_reason="", language="en")}
        self.sources.list_pages = lambda actor, page_ids=None: [pages[p] for p in page_ids if p in pages]
        self.sources.get_pages = lambda actor, ids, **kw: copy.deepcopy({p: pages[p] for p in ids})
        self.sources._select = lambda *args, **kw: [dict(material_id="21", content_id="drama2", material_name="Material", language="en", video_duration="15", media_url="https://socialkit-cdn.yingliang.tech/a.mp4")]
        self.sources._pool_enrich = lambda items, **kw: [{**m, "drama_name": "Other", "drama_description": ""} for m in items]
        self.probe = patch("features.fb_video_publish.episode_sources.video_duration", return_value=81.25)
        self.probe.start()
        self.addCleanup(self.probe.stop)
        self.store = Store(Path(self.tmp.name) / "test.sqlite", now_fn=lambda: datetime(2026, 11, 30, tzinfo=timezone.utc))
        self.service = Service(self.store, self.sources, "test-signing-key-" * 4, live_enabled=True)
        self.actor = dict(tenant_key="test", user_id="operator", user_name="Operator", is_admin=True, business_owner_id="1", sub_user_id="100")

    def preview(self, rows):
        return self.service.excel.preview(self.actor, dict(operation_id=uuid.uuid4().hex, filename="test.xlsx", content_base64=workbook(rows)))

    def submit(self, preview):
        return self.service.excel.submit(self.actor, dict(request=preview["request"], preview_token=preview["preview_token"], allow_repeat=False))

    def tasks(self):
        with closing(self.store.connect()) as conn:
            return [dict(r) for r in conn.execute("SELECT * FROM fb_video_task")]

    def test_mixed_import_and_uppercase_and_missing_are_row_local(self):
        preview = self.preview([row(EPISODE.upper()), row("21"), row(MISSING)])
        self.assertEqual(preview["summary"], dict(total=3, valid=2, skipped=1))
        self.assertEqual(preview["request"]["material_ids"], [EPISODE, "21"])
        self.assertIn("第2集", preview["items"][0]["material_name"])
        self.assertEqual(preview["skipped"][0]["code"], "episode_not_found")
        self.assertEqual(self.tasks(), [])
        self.assertEqual(self.db.calls[0][1], [EPISODE, MISSING, 3])

    def test_submit_keeps_episode_identity_attribution_and_is_idempotent(self):
        preview = self.preview([row(EPISODE)])
        first = self.submit(preview)
        again = self.submit(preview)
        self.assertEqual(first["batch_id"], again["batch_id"])
        self.assertTrue(again["idempotent"])
        task, = self.tasks()
        self.assertEqual(task["material_id"], EPISODE)
        self.assertEqual(parse_qs(urlsplit(task["long_url"]).query)["af_ad_id"], [EPISODE])
        validate_long_url(task["long_url"], task["ledger_id"])
        frozen = json.loads(task["snapshot_json"])["material"]
        self.assertEqual((frozen["episode_number"], frozen["duration_seconds"]), (2, 81.25))
        self.assertEqual(self.sources.get_materials([EPISODE], manual=True)[EPISODE], frozen)

    def test_source_drift_rejects_submit_without_task(self):
        preview = self.preview([row(EPISODE)])
        self.db.rows[EPISODE]["media_url"] = "https://img.tianmai.cn/resource/123/replaced.mp4"
        with self.assertRaises(DomainError) as caught:
            self.submit(preview)
        self.assertEqual(caught.exception.code, "preview_changed")
        self.assertEqual(self.tasks(), [])

    def test_duplicate_case_does_not_create_second_task(self):
        preview = self.preview([row(EPISODE), row(EPISODE.upper())])
        self.assertEqual(preview["summary"], dict(total=2, valid=1, skipped=1))
        self.assertEqual(preview["skipped"][0]["code"], "duplicate_pair")

    def test_page_precision_and_formulas_remain_rejected(self):
        _, rows, errors, _ = read_workbook("test.xlsx", workbook([row(EPISODE, page=1234567890123456), row("=1+2"), row("21")]))
        self.assertEqual([e["code"] for e in errors], ["excel_id_precision", "excel_formula_not_allowed"])
        self.assertEqual(rows[0]["material_id"], "21")

    def test_other_product_and_missing_media_skip_only_the_row(self):
        self.db.rows[EPISODE]["app_id"] = "999"
        preview = self.preview([row(EPISODE), row("21")])
        self.assertEqual(preview["summary"]["valid"], 1)
        self.assertEqual(preview["skipped"][0]["code"], "episode_product_mismatch")

    def test_media_probe_failure_is_row_local(self):
        with patch("features.fb_video_publish.episode_sources.video_duration", side_effect=ValueError()):
            preview = self.preview([row(EPISODE), row("21")])
        self.assertEqual(preview["summary"]["valid"], 1)
        self.assertEqual(preview["skipped"][0]["code"], "episode_media_unavailable")

    def test_original_and_random_use_same_exact_source(self):
        preview = self.preview([row(EPISODE, mode="随机模板")])
        self.submit(preview)
        task, = self.tasks()
        self.assertEqual(task["processing_mode"], "random_overlay")
        self.assertEqual(json.loads(task["snapshot_json"])["material"]["media_url"], self.db.rows[EPISODE]["media_url"])

    def test_original_worker_revalidates_and_sends_exact_episode_url(self):
        from features.fb_video_publish.worker import Worker
        from features.fb_auto_posts.publisher import GraphResult
        self.submit(self.preview([row(EPISODE)]))
        with closing(self.store.connect()) as conn:
            conn.execute("UPDATE fb_video_task SET link_state='ready'")
        calls = []
        credential = SimpleNamespace(credential_id="1", fb_user_id="1", token="fake")
        def publish(page, credentials, url, caption, **kw):
            calls.append(url)
            return GraphResult("success", post_id="11_test")
        worker = Worker(self.store, SimpleNamespace(eligible_credentials=lambda *a, **kw: [credential]), None,
                        SimpleNamespace(publish_video=publish), sources=self.sources, live_enabled=True,
                        readback=lambda *a: None)
        worker.execute_next()
        self.assertEqual(calls, [self.db.rows[EPISODE]["media_url"]])
        self.assertEqual(self.tasks()[0]["status"], "submitted")

    def test_manual_pool_rules_do_not_start_accepting_episode_ids(self):
        with self.assertRaises(Exception):
            self.sources.get_materials([EPISODE], page_pool=True)

    def test_random_preparer_allows_catalog_host_and_rejects_other_origins(self):
        tree = ast.parse((Path(__file__).resolve().parents[1] / "features/fb_gpu/prepare_worker.py").read_text())
        fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "validate_request")
        namespace = dict(Mapping=Mapping, JOB_RE=re.compile(r"fb-page-[a-f0-9]{48}"), PROFILE="test",
                         urlsplit=urlsplit, PrepareWorkerError=DomainError)
        exec(compile(ast.Module(body=[fn], type_ignores=[]), "prepare_validator", "exec"), namespace)
        request = dict(job_id="fb-page-" + "a" * 48, content_id="drama1", source_url="https://img.tianmai.cn/a.mp4",
                       source_trim_tail_seconds=0, video_template="random_overlay", expected_profile="test")
        config = SimpleNamespace(profile="test", allowed_source_hosts=())
        self.assertEqual(namespace["validate_request"](request, config)["source_url"], request["source_url"])
        for url in ("https://evil.test/a.mp4", "http://img.tianmai.cn/a.mp4", "https://img.tianmai.cn:444/a.mp4"):
            with self.subTest(url=url), self.assertRaises(DomainError):
                namespace["validate_request"]({**request, "source_url": url}, config)

    def test_source_url_keeps_restricted_https_origins(self):
        for url in ["http://img.tianmai.cn/a.mp4", "https://evil.test/a.mp4", "https://img.tianmai.cn:444/a.mp4", "https://user@img.tianmai.cn/a.mp4"]:
            with self.subTest(url=url), self.assertRaises(ValueError):
                episode_url(url)


if __name__ == "__main__":
    unittest.main()
