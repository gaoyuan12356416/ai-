"""Exercise HTTP contracts with real receipts and isolated SQLite, never a live submission."""

import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "features"))
from ai_video_editing.runtime import Runtime, Fault, packed
from clip_batches.api import api
from clip_batches.store import Store
from clip_batches.processing import Coordinator
from clip_batches.sources import Sources


class Batches(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        catalog = SimpleNamespace(platform=SimpleNamespace(DB_NAME="fake"))
        self.src = Sources(catalog)
        self.src.products = lambda actor: [dict(id=1479, name="Dramawave", catalog="dramawave")]
        self.src._lookup = lambda cat, kind, ids, languages=(): {
            i: [
                dict(
                    cid="AA" + str(j),
                    title="Test",
                    language=lang,
                    free=2,
                    episodes="1,2,3",
                    app="app",
                    country="US",
                )
                for j, lang in enumerate(["en", "en", "pt", "es"])
            ]
            for i in ids
        }
        self.store = Store(root / "db", self.src)
        self.rt = Runtime(root / "rt")
        self.co = Coordinator(self.store, self.rt, Mock())
        self.actor = dict(
            tenant_key="A", user_id="user1", admin=False, email="test@example.org", name="Tester"
        )
        self.other = dict(self.actor, tenant_key="B")
        self.cfg = dict(
            name="海外素材",
            enabled=True,
            catalog="dramawave",
            product_id=1479,
            free_only=True,
            languages=[],
            style="hook",
            min_seconds=30,
            max_seconds=180,
            distribution="total",
            mode="independent",
            variants=1,
            intake="review",
        )

    def call(self, path, data=None, actor=None):
        return api(self.store, actor or self.actor, "GET" if data is None else "POST", path, data or {})

    def draft(self, **opts):
        self.tpl = self.call("/templates", dict(self.cfg, **opts))
        result = self.call(
            "/preview",
            dict(template_id=self.tpl["id"], version=1, kind="resource", rows=[dict(id="RES_2", count=30)]),
        )
        self.assertTrue(all(v["episodes"] == 2 for v in result["items"]))
        self.req = dict(
            operation_id="order_1",
            token=result["token"],
            items=[dict(key=v["key"], count=v["count"]) for v in result["items"]],
        )
        return result["items"]

    def test_limit_counts_final_versions_across_languages_and_rejects_before_acceptance(self):
        self.draft(max_materials=5, distribution="each", mode="variant", variants=3)
        for item, n in zip(self.req["items"], [2, 1, 2, 1]):
            item["count"] = n
        with self.assertRaisesRegex(Fault, "5 条"):
            self.call("/batches", dict(self.req, max_materials=99))
        with self.store.db() as db:
            for table in ("batches", "targets"):
                self.assertEqual(db.execute("SELECT count(*) FROM "+table).fetchone()[0], 0)
        self.req["items"].pop()
        bid = self.call("/batches", self.req)["id"]
        self.assertEqual(self.call("/batches/"+bid)["total"], 5)
        self.assertEqual(self.call("/batches", self.req)["id"], bid)

    def test_limit_edit_copy_and_clear(self):
        for value in (0, -1, 1.5, True, "5"):
            with self.assertRaises(Fault):
                self.call("/templates", dict(self.cfg, max_materials=value))
        cfg = self.call("/templates", dict(self.cfg, max_materials=5))
        old_client = dict(self.cfg, id=cfg["id"], version=1, name="Edited")
        updated = self.call("/templates", old_client)
        self.assertEqual(updated["max_materials"],5)
        cleared = self.call("/templates", dict(updated, max_materials=None))
        self.assertNotIn("max_materials",cleared)

    def test_closed_before_start_excluded_from_work_and_shortage(self):
        self.draft()
        bid = self.call("/batches", self.req)["id"]
        prior = self.call("/batches/" + bid)
        first = prior["targets"][0]
        with self.store.db(True) as db:
            db.execute("""UPDATE targets SET done=1,target=json_set(target,'$.count',0),
                          state=? WHERE id=?""",
                       (packed(dict(closed_before_start=dict(original_count=first["count"]))), first["id"]))
        detail = self.call("/batches/" + bid)
        listing = self.call("/batches")["items"][0]
        for result in (listing, detail):
            self.assertEqual(result["total"], prior["total"] - first["count"])
            self.assertEqual(result["closed_before_start"], first["count"])
            self.assertIn("已关闭", result["stage"])
            self.assertFalse(result["shortage"])
        self.assertNotIn(first["id"], {x["id"] for x in detail["targets"]})

    def test_dw_order_duration_is_frozen_and_not_shared(self):
        self.src.products = lambda actor: [dict(id=3214, name="DW", catalog="dramawave")]
        spec = dict(self.cfg, product_id=3214, free_only=False, style="dw_romance",
                    languages=["en"], min_seconds=600, max_seconds=1800)
        template = self.call("/templates", spec)
        self.assertEqual(5, template["default_count"])
        request = dict(template_id=template["id"], version=1, kind="auto", rows=[dict(id="38296", count=5)])
        draft = self.call("/preview", dict(request, min_seconds=900, max_seconds=900))
        self.assertEqual([3, 2], [row["count"] for row in draft["items"]])
        self.assertEqual([3, 3], [row["episodes"] for row in draft["items"]])
        body = dict(token=draft["token"], operation_id="op_dw",
                    items=[dict(key=i["key"], count=i["count"]) for i in draft["items"]])
        bid = self.call("/batches", body)["id"]
        self.assertEqual(bid, self.call("/batches", body)["id"])
        batch = self.call("/batches/" + bid)
        self.assertEqual(5, batch["total"])
        self.assertEqual((900, 900), tuple(batch["template"][k] for k in ("min_seconds", "max_seconds")))
        self.assertEqual(1800, self.call("/templates")["items"][0]["max_seconds"])
        for overrides in (dict(min_seconds=59), dict(max_seconds=1801), dict(min_seconds=610, max_seconds=609)):
            with self.assertRaises(Fault):
                self.call("/preview", dict(request, **overrides))
        for overrides in (dict(style="long"), dict(catalog="moboreels"), dict(mode="mixed"),
                          dict(intake="auto"), dict(product_id=1479), dict(default_count=0)):
            with self.assertRaises(Fault):
                self.call("/templates", dict(spec, **overrides))
        with self.assertRaises(Fault):
            self.call("/preview", request, self.other)

    def test_romance_uses_product_catalog_and_review_across_all_products(self):
        from clip_batches.sources import PRODUCTS
        self.src.products = lambda actor: [dict(id=i, name=str(i), catalog=c) for i, c in PRODUCTS.items()]
        for pid, catalog in PRODUCTS.items():
            with self.subTest(product=pid):
                spec = dict(self.cfg, product_id=pid, catalog=catalog, style="dw_romance",
                            free_only=True, min_seconds=60, max_seconds=600, intake="review")
                template = self.call("/templates", spec)
                self.assertEqual((pid, catalog, "review"), tuple(template[k] for k in ("product_id", "catalog", "intake")))
                example = dict(cid="1001", title="Series", lang=3, language="en", free=2,
                               locale="en-US", series_code="R01", app="app", country="US", episodes="1,2,3")
                self.src._lookup = Mock(side_effect=[{}, {"R01": [example]}])
                draft = self.call("/preview", dict(template_id=template["id"], version=1, kind="auto",
                                                 rows=[dict(id="R01", count=1)]))
                self.assertEqual([(catalog, "drama"), (catalog, "resource")],
                                 [call.args[:2] for call in self.src._lookup.call_args_list])
                self.assertEqual(2, draft["items"][0]["episodes"])
                for change in (dict(intake="auto"), dict(mode="mixed"),
                               dict(catalog="moboreels" if catalog=="dramawave" else "dramawave")):
                    with self.assertRaises(Fault):
                        self.call("/templates", dict(spec, **change))
                if catalog == "netshort":
                    with self.assertRaises(Fault):
                        self.call("/templates", dict(spec, free_only=False))
        # An unassigned product cannot be selected by posting a valid pair manually.
        self.src.products = lambda actor: []
        with self.assertRaises(Fault):
            self.call("/templates", dict(spec, product_id=2373, catalog="moboreels"))

    def test_highlight_replaces_only_templates_and_new_orders(self):
        from clip_batches import engine
        self.draft(mode="mixed", variants=2, distribution="each", max_materials=999)
        self.assertEqual(self.tpl["style"], "dw_highlight")
        old = {k:v for k,v in self.tpl.items() if k!="default_count"}
        old["style"]="hook"
        with self.store.db(True) as db:
            raw=packed(old)
            db.execute("update templates set config=?", (raw,))
            db.execute("update drafts set template=?", (raw,))
            db.execute("insert into batches values(?,?,?,?,?,?,?,?)",
                       ("past","actor","{}",raw,"2026","op","digest","token"))
        Store(self.store.path, self.src)
        Store(self.store.path, self.src)
        saved, = self.call("/templates")["items"]
        self.assertEqual(saved, dict(old, style="dw_highlight",default_count=1))
        with self.store.db() as db:
            self.assertEqual(db.execute("select config from batches where id='past'").fetchone()[0],raw)
        self.assertIsNone(engine._strategy(old))
        bid = self.call("/batches", self.req)["id"]
        actual = self.call("/batches/"+bid)["template"]
        self.assertIs(engine._strategy(actual),engine.dw_highlight)
        self.assertEqual((actual["mode"],actual["variants"],actual["min_seconds"],actual["max_seconds"]),
                         ("mixed",2,30,180))

    def test_mobo_highlight_keeps_product_and_resolves_only_its_own_materials(self):
        products = [dict(id=3642, name="社媒moboreel", catalog="moboreels")]
        self.src.products = lambda actor: products
        spec = dict(self.cfg, product_id=3642, catalog="moboreels", style="dw_highlight",
                    min_seconds=600, max_seconds=1800, languages=["zh-tw", "en"], free_only=False)
        saved = self.call("/templates", spec)
        paused = self.call("/templates", dict(saved, enabled=False))
        self.assertEqual(paused, self.call("/templates")["items"][0])
        self.assertEqual((3642, "moboreels", "社媒moboreel", False, ["zh-tw", "en"]),
                         tuple(paused[k] for k in ("product_id", "catalog", "product_name", "enabled", "languages")))
        products.append(dict(id=3214, name="Drama-社媒专用素材", catalog="dramawave"))
        for change in (dict(catalog="dramawave"), dict(product_id=3214), dict(product_id=2373)):
            with self.assertRaises(Fault):
                self.call("/templates", dict(spec, **change))
        template = self.call("/templates", dict(paused, enabled=True))
        self.src.cat.query = Mock(return_value=[
            dict(id="12", cid="1001", language="en"), dict(id="13", cid="1001", language="ko")])
        self.src.cat.episodes = Mock(return_value=dict(items=[dict(number=i) for i in range(1, 4)]))

        def originals(catalog, kind, ids, languages=()):
            self.assertEqual(("moboreels", "drama"), (catalog, kind))
            return {"1001": [dict(cid="1001", lang=3, title="Series", free=1)]} if "1001" in ids else {}

        self.src._lookup = originals
        draft = self.call("/preview", dict(template_id=template["id"], version=template["version"], kind="auto",
                           rows=[dict(id=i, count=2) for i in ("1001", "12", "13")]))
        main, same, other = draft["items"]
        self.assertEqual(("moboreels", "1001", 4, 3),
                         tuple(main[k] for k in ("catalog", "content_id", "count", "episodes")))
        self.assertIn("合并", same["error"])
        self.assertTrue(other["error"])
        sql = self.src.cat.query.call_args.args[0]
        self.assertIn(products[0]["name"].encode().hex(), sql)
        self.assertNotIn(products[1]["name"].encode().hex(), sql)

    def test_highlight_resolves_materials_and_freezes_per_drama_totals(self):
        self.src.products = lambda actor: [dict(id=3214, name="DW", catalog="dramawave")]
        spec = dict(self.cfg, product_id=3214, free_only=False, style="dw_highlight",
                    languages=["en", "ja", "ko"], min_seconds=600, max_seconds=1800)
        template = self.call("/templates", spec)
        self.assertTrue(template["enabled"])
        self.assertEqual(5, template["default_count"])
        for invalid in (dict(min_seconds=-1), dict(max_seconds=0), dict(min_seconds=1810),
                        dict(max_seconds=2.5), dict(min_seconds=True)):
            with self.assertRaises(Fault):
                self.call("/templates", dict(spec, **invalid))
        self.src.cat.query = Mock(return_value=[
            dict(id="12", cid="B", language="ko"), dict(id="13", cid="B", language="ko"),
            dict(id="14", cid="C", language=""), dict(id="15", cid="B", language="ja"),
        ])
        languages = {"A": "en", "B": "ko", "C": "ja", "14": "ja"}
        self.src._lookup = lambda catalog, kind, ids, langs=(): {
            i: [dict(cid=i, title="Series " + i, app="app", country="US", language=languages[i],
                     free=1, episodes="1,2,3,4,5")] for i in ids if i in languages}
        req = dict(template_id=template["id"], version=1, kind="auto",
                   rows=[dict(id=i, count=n) for i, n in [("A", 3), ("12", 2), ("13", 5), ("14", 9), ("15", 1)]])
        draft = self.call("/preview", req)
        a, b, dup, conflict, invalid = draft["items"]
        self.assertEqual(("A", 3, 5), (a["content_id"], a["count"], a["episodes"]))
        self.assertEqual(("B", 7, 5), (b["content_id"], b["count"], b["episodes"]))
        self.assertIn("合并", dup["error"])
        self.assertIn("指定 ID 类型", conflict["error"])
        self.assertTrue(invalid["error"])
        self.assertTrue(all("source_key" not in item for item in draft["items"]))
        with self.assertRaises(Fault):
            self.call("/preview", dict(req, min_seconds=1801))
        detail = self.call("/preview", dict(req, kind="material", rows=[dict(id="14", count=3)]))
        self.assertEqual("C", detail["items"][0]["content_id"])
        body = dict(token=draft["token"], operation_id="op_highlight",
                    items=[dict(key=v["key"], count=v["count"]) for v in (a, b)])
        bid = self.call("/batches", body)["id"]
        self.assertEqual(bid, self.call("/batches", body)["id"])
        self.assertEqual(10, self.call("/batches/" + bid)["total"])

    def test_distribution_versions_and_replay(self):
        self.assertEqual([v["count"] for v in self.draft()], [5, 5, 10, 10])
        with self.assertRaises(Fault):
            self.call("/batches", self.req, self.other)
        bid = self.call("/batches", self.req)["id"]
        self.assertEqual(bid, self.call("/batches", self.req)["id"])
        self.req["items"][0]["count"] = 50
        with self.assertRaises(Fault):
            self.call("/batches", self.req)
        self.call("/templates", dict(self.tpl, enabled=False))
        self.assertTrue(self.call("/batches/" + bid)["template"]["enabled"])
        self.assertEqual(self.call("/batches/" + bid)["total"], 30)
        self.assertEqual(self.call("/batches", actor=self.other)["items"], [])
        with self.assertRaises(Fault):
            self.call("/batches/" + bid, actor=self.other)
        with self.assertRaises(Fault):
            self.call("/batches/daily-20261218", actor=self.other)
        with self.assertRaises(Fault):
            self.call("/templates", self.tpl)

    def test_change_requires_fresh_preview(self):
        self.assertEqual([v["count"] for v in self.draft(distribution="each")], [15, 15, 30, 30])
        self.call("/templates", dict(self.tpl, intake="auto"))
        with self.assertRaises(Fault):
            self.call("/batches", self.req)
        self.assertFalse(self.call("/batches")["items"])

    def test_started_drama_gets_the_next_free_import_before_another_first_page(self):
        self.draft()
        self.call("/batches", self.req)
        with self.store.db(True) as db:
            ids = [r["id"] for r in db.execute("SELECT id FROM targets ORDER BY rowid")]
            db.execute("UPDATE targets SET stage='等待剧集导入队列',next_at=0")
            db.execute("UPDATE targets SET progress=30,next_at=1 WHERE id=?", (ids[-1],))
        with patch.object(self.co, "advance") as advance:
            self.assertTrue(self.co.step(light=True))
            self.assertEqual(ids[-1], advance.call_args.args[0]["id"])
            self.co.busy.add(ids[-1])
            self.assertTrue(self.co.step(light=True))
            self.assertEqual(ids[0], advance.call_args.args[0]["id"])

    def test_batch_summary_aggregates_stages_without_replacing_target_progress(self):
        self.draft()
        path = "/batches/" + self.call("/batches", self.req)["id"]
        stages = ["渲染中 0/1", "AI 选段 · 第1–6集", "渲染中 2/5", "导入剧集 0/6"]
        with self.store.db(True) as db:
            ids = [r["id"] for r in db.execute("SELECT id FROM targets ORDER BY rowid")]
            db.executemany("UPDATE targets SET stage=? WHERE id=?", zip(stages, ids))
        summary = self.call("/batches")["items"][0]
        self.assertEqual(summary["stage"], "渲染队列 2 项 · AI 选段 1 项 · 导入剧集 1 项")
        self.assertEqual([t["stage"] for t in self.call(path)["targets"]], stages)

    def finish_one(self, intake):
        self.draft(intake=intake)
        self.req["items"] = [dict(self.req["items"][0], count=1)]
        self.path = "/batches/" + self.call("/batches", self.req)["id"]
        self.src.verify_range = lambda config, t: t["episodes"]
        self.tid = "at_" + "0" * 32
        self.co.engine.step = Mock(
            return_value=dict(
                state={},
                stage="已剪完",
                progress=100,
                done=True,
                error="",
                outputs=[dict(task_id=self.tid, script="a", status="ready", segments="第1集")],
            )
        )
        self.assertTrue(self.co.step())
        self.assertFalse(self.co.step())
        self.assertEqual(self.call(self.path)["finished"], 1)
        with self.assertRaises(Fault):
            self.store.media(self.other, self.tid)

    def test_review_and_unknown_receipt(self):
        self.finish_one("review")
        self.assertFalse(self.co.prepare())
        self.assertEqual(self.call(self.path)["review"], 1)
        with self.assertRaises(Fault):
            self.call(self.path + "/approve", dict(ids=[self.tid]), self.other)
        self.call(self.path + "/approve", dict(ids=[self.tid]))
        with self.assertRaises(Fault):
            self.call(self.path + "/approve", dict(ids=[self.tid]))
        self.simulate_intake()

    def test_auto_no_double_write(self):
        self.finish_one("auto")
        self.assertEqual(self.call(self.path)["pending_intake"], 1)
        self.simulate_intake()

    def test_pending_render_survives_later_selection_failure(self):
        self.finish_one("review")
        with self.store.db(True) as db:
            db.execute("UPDATE targets SET failures=1,error='next page failed'")
            db.execute(
                "UPDATE outputs SET intake='', output=?",
                (packed(dict(task_id=self.tid, script="a", status="running")),),
            )
        self.assertEqual(self.call(self.path)["status"], "running")
        self.co.stop.set()
        with patch(
            "clip_batches.processing._outputs",
            return_value=[dict(task_id=self.tid, script="a", status="ready")],
        ):
            self.co.reconcile_renders()
        self.assertEqual(self.call(self.path)["review"], 1)
        self.assertFalse(self.co.prepare())

    def simulate_intake(self):
        io = self.co.workflow.io
        t = self.co.engine.step.call_args.args[2]
        item = dict(version=1, sha256="1" * 64, width=720, height=1280, duration_ms=56000)
        assoc = dict(product=t["catalog"], source_key=t["key"])
        io.request.return_value = dict(app_id=1479)
        io.formal.return_value = ("", "", "")
        io.submit.return_value = ("unknown", "", "待核对")
        with patch("clip_batches.processing.delivery.frozen_task", return_value=(item, {})), patch(
            "clip_batches.processing.delivery.association", return_value=assoc
        ), patch("clip_batches.processing.resolve_drama", return_value=dict(assoc, product_id=3214)), patch(
            "clip_batches.processing.output_storage.record", return_value={}
        ), patch(
            "clip_batches.processing.output_storage.file_size", return_value=123
        ):
            self.assertTrue(self.co.prepare())
            self.assertFalse(self.co.prepare())
            self.assertEqual(io.request.call_args.args[1]["product_id"], 1479)
            self.assertEqual(io.request.call_args.args[1]["target_name"], "Dramawave")
            self.assertEqual(io.request.return_value["category"], "fine cut")
            self.assertTrue(self.co.workflow.tick())
            receipt = self.call(self.path)
            self.assertEqual((receipt["unknown"], receipt["stored"], receipt["finished"]), (1, 0, 1))
            with self.assertRaises(Fault):
                self.call(self.path + "/retry", dict(ids=[self.tid]))
            with self.store.db(True) as db:
                db.execute("UPDATE ai_youtube_final_material SET next_at=0")
            io.formal.return_value = ("42", "138", "")
            self.assertTrue(self.co.workflow.tick())
            self.assertEqual(io.submit.call_count, 1)
            self.assertEqual(self.call(self.path)["status"], "ready")
            self.assertEqual(self.call(self.path)["stored"], 1)

    def test_related_failure_is_local(self):
        self.finish_one("auto")
        self.co.enroll = Mock(side_effect=Fault("denied", "产品受限", 403))
        self.assertTrue(self.co.prepare())
        item = self.call(self.path)
        self.assertEqual((item["finished"], item["intake_failed"]), (1, 1))
        self.assertEqual(self.call(self.path + "/retry", dict(ids=[self.tid])), dict(count=1))
        self.assertFalse(self.co.step())
        self.assertEqual(self.call(self.path)["pending_intake"], 1)

    def test_free_unknown_excluded(self):
        items = self.src._versions(
            self.cfg,
            [dict(cid="1", app="app", country="US", language="en", free=None, title="A", episodes="1,2")],
        )
        self.assertTrue(items[0]["error"])
        self.assertEqual(items[0]["episodes"], [])
