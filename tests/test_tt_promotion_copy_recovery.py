import sqlite3
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock, patch

from features.tt_promotion import copy_notices, pub_copy
from features.tt_promotion.pub_store import DDL, connection, dump, iso, now


class CaptionRecoveryTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "promotion.sqlite3"
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript(DDL)
            db.execute("CREATE TABLE tt_auto_template_version(template_id,version,config_json)")
            db.execute("INSERT INTO tt_auto_template_version VALUES(2,2,?)", (dump({"ai_copy": True}),))
            db.execute("CREATE TABLE tt_auto_task(id,run_id INTEGER,account_id TEXT,status)")
            db.commit()
        with connection(self.path, write=True) as db:
            pub_copy.install(db)
            pub_copy.install(db)
            db.execute("""INSERT INTO ttp_job VALUES(8,'request','hash',2,2,'TT 测试','t','{}','manual','{}',?)""",
                       (iso(now()),))

    def add_copy(self, account="1", manual=None, ai_copy=True):
        with connection(self.path, write=True) as db:
            slot = "slot-" + account
            stamp = iso(now())
            db.execute("""INSERT INTO ttp_slot(slot_key,job_id,account_id,scheduled_at,state,changed_at,
                       account_json,material_id,native_run_id) VALUES(?,8,?,?,'reserved',?,?,?,?)""",
                       (slot, account, stamp, stamp, dump({"display_name": "Channel " + account}), account, int(account)))
            pub_copy.submit(db, slot, {"drama_language": "en"},
                            {"drama_name": "The visitor", "description": "The visitor arrives at night.", "content_id": "D"},
                            {"caption_template": "Look up {code}", "ai_copy": ai_copy}, manual)
        return slot

    def rows(self, query):
        with connection(self.path) as db:
            return [tuple(row) for row in db.execute(query)]

    def due(self):
        with connection(self.path, write=True) as db:
            db.execute("UPDATE ttp_copy SET next_at='' WHERE state='waiting'")
            db.execute("UPDATE ttp_copy_provider SET until_at=0")

    def test_shared_wait_does_not_consume_attempts_or_fallback_and_alerts_batch_once(self):
        for account in ("1", "2"):
            self.add_copy(account)
        self.add_copy("3", manual="Operator text")
        self.add_copy("4", ai_copy=False)
        until = time.time() + 240
        provider = Mock(side_effect=pub_copy.RateLimited(until=until))
        self.assertTrue(pub_copy.process_one(self.path, provider))
        self.assertTrue(pub_copy.process_one(self.path, provider))
        self.assertFalse(pub_copy.process_one(self.path, provider))
        self.assertEqual(self.rows("SELECT state,attempts,failures,caption_body FROM ttp_copy WHERE source=''"),
                         [("waiting", 0, 0, "")] * 2)
        self.assertEqual(self.rows("SELECT count(*) FROM ttp_copy_notice"), [(1,)])
        self.due()
        for _ in range(2):
            self.assertTrue(pub_copy.process_one(self.path, lambda _: "AI with {code}"))
        self.assertEqual(self.rows("SELECT source,attempts FROM ttp_copy ORDER BY slot_key"),
                         [("ai", 1), ("ai", 1), ("manual", 0), ("template", 0)])

    def test_same_drama_rewrites_even_when_only_tags_or_code_change(self):
        self.add_copy()
        self.add_copy("2")
        old = "🔍 【{code}】\n👉 See the bio link.\n\nHer children ask a king to acknowledge them.\n\n#family #king"
        repeated = old.replace("#family", "#fantasy")
        fresh = "🔍 【{code}】\n👉 Search via my bio.\n\nSix years ago a mermaid princess met a stranger.\n\n#fantasy #time"
        provider = Mock(side_effect=[old, repeated, fresh])
        pub_copy.process_one(self.path, provider)
        pub_copy.process_one(self.path, provider)
        self.assertEqual([r[0] for r in self.rows("SELECT caption_body FROM ttp_copy ORDER BY rowid")], [old, fresh])
        first = provider.call_args_list[0].args[0]["general_angle"]
        second = provider.call_args_list[1].args[0]
        self.assertNotEqual(first, second["general_angle"])
        self.assertEqual(second["recent_captions"], [dict(pub_copy.caption_parts(old), angle=first)])

    def test_optional_rewrite_failure_keeps_valid_first_caption(self):
        self.add_copy()
        self.add_copy("2")
        old = "🔍 【{code}】\n👉 Use the bio link.\n\nThe queen threatens the children.\n\n#queen #family"
        provider = Mock(side_effect=[old, old, pub_copy.RateLimited(retry_after=12)])
        pub_copy.process_one(self.path, provider)
        pub_copy.process_one(self.path, provider)
        self.assertEqual(self.rows("SELECT state,source FROM ttp_copy"), [("final","ai")] * 2)
        self.assertEqual(provider.call_count, 3)

    def test_native_429_honors_retry_after_for_neighbor_then_resumes(self):
        self.add_copy()
        self.add_copy("2")
        before = time.time()
        provider = Mock(side_effect=pub_copy.RateLimited(retry_after=155))
        for _ in range(2):
            pub_copy.process_one(self.path, provider)
        self.assertEqual(provider.call_count, 1)
        self.assertGreaterEqual(self.rows("SELECT until_at FROM ttp_copy_provider")[0][0], before + 155)
        self.assertEqual(self.rows("SELECT attempts,failures FROM ttp_copy ORDER BY slot_key"), [(1, 0), (0, 0)])
        self.due()
        for _ in range(2):
            pub_copy.process_one(self.path, lambda _: "AI with {code}")
        self.assertEqual(self.rows("SELECT source FROM ttp_copy"), [("ai",), ("ai",)])
        self.assertEqual(self.rows("SELECT count(*) FROM ttp_copy_provider"), [(0,)])

    def test_permanent_failures_and_invalid_macro_share_one_unattempted_notice(self):
        one = self.add_copy()
        fail = Mock(side_effect=ValueError("insufficient_evidence"))
        pub_copy.process_one(self.path, fail)
        self.due()
        pub_copy.process_one(self.path, fail)
        other = self.add_copy("2")
        pub_copy.process_one(self.path, lambda _: "AI with {code}")
        with connection(self.path, write=True) as db:
            pub_copy.fail_expansion(db, one)
            pub_copy.fail_expansion(db, other)
            pub_copy.fail_expansion(db, other)
        self.assertEqual(self.rows("SELECT state FROM ttp_copy"), [("failed",), ("failed",)])
        notices = self.rows("SELECT body FROM ttp_copy_notice ORDER BY rowid")
        self.assertEqual(len(notices), 1)
        self.assertIn("素材缺少可用剧情依据", notices[0][0])
        self.assertIn("推广码", notices[0][0])

    def test_uncertain_delivery_keeps_identity_and_never_replays_outside_feishu_window(self):
        with connection(self.path, write=True) as db:
            copy_notices.record(db, 8, "event", "original body")
        send = Mock(side_effect=[TimeoutError(), TimeoutError()])
        with patch.object(copy_notices.time, "time", return_value=10000):
            copy_notices.deliver_one(self.path, sender=send)
        with patch.object(copy_notices.time, "time", return_value=10100):
            copy_notices.deliver_one(self.path, sender=send)
        with patch.object(copy_notices.time, "time", return_value=14000):
            copy_notices.deliver_one(self.path, sender=send)
        self.assertEqual(send.call_args_list[0], send.call_args_list[1])
        self.assertEqual(self.rows("SELECT state,attempts,message_id FROM ttp_copy_notice"), [("unknown", 2, "")])

    def test_historical_notice_keeps_publication_facts_and_one_message_receipt(self):
        for n, state in (("1", "published"), ("2", "no_candidate")):
            slot = self.add_copy(n)
            with connection(self.path, write=True) as db:
                db.execute("UPDATE ttp_copy SET state='final',source='template',reason='历史回退' WHERE slot_key=?", (slot,))
                db.execute("INSERT INTO tt_auto_task VALUES(?,?,?,?)", (n, int(n), n, state))
        original = self.rows("SELECT * FROM tt_auto_task") + self.rows("SELECT * FROM ttp_copy")
        key = copy_notices.queue_historical_batch(self.path, 8)
        send = Mock(side_effect=[RuntimeError("missing Feishu appId/appSecret"), "om_verified"])
        with patch.object(copy_notices.time, "time", return_value=10000):
            copy_notices.deliver_one(self.path, event=key, sender=send)
        with patch.object(copy_notices.time, "time", return_value=15000):
            copy_notices.deliver_one(self.path, event=key, sender=send)
        self.assertEqual(original, self.rows("SELECT * FROM tt_auto_task") + self.rows("SELECT * FROM ttp_copy"))
        self.assertEqual(self.rows("SELECT state,message_id,attempts FROM ttp_copy_notice"), [("sent", "om_verified", 2)])
        self.assertEqual(copy_notices.queue_historical_batch(self.path, 8), key)
        self.assertFalse(copy_notices.deliver_one(self.path, event=key, sender=send))
        self.assertIn("复核无合格素材", send.call_args.args[1])
        self.assertIn("已发布", send.call_args.args[1])
