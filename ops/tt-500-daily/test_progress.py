import gzip
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from progress import allocate, deliver, make_card, snapshot, DefiniteFailure, DeliveryUnknown


class ProgressTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.plan = dict(goal=10, chat_id="group", window="12月16日至22日",
                         initial={"en": 2}, targets={"en": 6, "ro": 4})
        self.data = dict(counts={"en": 3}, defaults=1, excluded=0)
        self.sender = Mock(return_value={"message_id": "receipt"})

    def test_apportion_and_preserve_excess(self):
        self.assertEqual(allocate({"en": 60, "ro": 40}, {"en": 100, "zh-tw": 2}, 500),
                         {"en": 299, "ro": 199, "zh-tw": 2})
        self.assertEqual(allocate({"en": 8, "ro": 1, "de": 1}, {"de": 6, "ro": 2}, 10),
                         {"en": 2, "ro": 2, "de": 6})
        self.assertEqual(allocate({"ro": 1, "en": 1}, {}, 5), {"ro": 2, "en": 3})

    def populate(self, rel, sql):
        path = self.root/rel
        path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(path)
        db.executescript(sql)
        db.close()

    def test_live_scope_and_language(self):
        self.populate("tt-promotion/promotion.sqlite3", """
        CREATE TABLE promotion_channel_directory(tenant,account_ids_json);
        INSERT INTO promotion_channel_directory VALUES ('team','["1","2","3","4","5","6","7","8","9"]');
        CREATE TABLE promotion_channel_setting(tenant,account_id,language,enabled);
        INSERT INTO promotion_channel_setting VALUES ('team','1','pt',NULL),('team','2',NULL,1),
        ('team','4','ja',0),('else','1','ro',1),('team','10','ko',1);
        """)
        self.populate("tt-post-publisher/tt-post.sqlite3", """
        CREATE TABLE tt_post_account_setting(account_id,drama_language);
        INSERT INTO tt_post_account_setting VALUES ('1','ro'),('2','JP');
        """)
        self.populate("tt-accounts/state/accounts.sqlite3", """
        CREATE TABLE accounts(id,tenant_key,client_id,open_id,disconnected,verified);
        INSERT INTO accounts VALUES (1,'team','app','a',0,1),(2,'team','app','b',0,1),
        (3,'team','app','c',0,1),(4,'team','app','d',0,1),(5,'team','app','e',1,1),
        (6,'team','else','f',0,1),(7,'else','app','g',0,1),(8,'team','app','a',0,1),
        (9,'team','app','i',0,0),(10,'team','app','j',0,1);
        CREATE TABLE channel_bindings(tenant,channel_id,account_id);
        INSERT INTO channel_bindings SELECT tenant_key,CAST(id AS TEXT),id FROM accounts;
        """)
        info = snapshot("team", "app", self.root)
        self.assertEqual(info, dict(counts={"pt-br": 1, "ja": 1, "en": 1}, defaults=1, excluded=6))
        path = self.root/"tt-assignment/state/accounts.json.gz"
        path.parent.mkdir(parents=True)
        with gzip.open(path, "wt", encoding="utf8") as f:
            json.dump({"product_id": 1479, "checked_at": 1797996066,
                       "channels": [{"channel": i} for i in [1, 1, 5, 10]]}, f)
        self.assertEqual(snapshot("team", "app", self.root)["matched"], 1)
        with self.assertRaises(ValueError):
            snapshot("other", "app", self.root)

    def send(self, day="2026-12-24"):
        return deliver(self.plan, day, self.data, self.root, self.sender)

    def test_once_and_next_day(self):
        self.assertEqual(self.send()["message_id"], "receipt")
        self.assertEqual(self.send()["status"], "already_sent")
        self.sender.assert_called_once()
        self.assertIn("较启动时 +1", str(self.sender.call_args.args[2]))
        self.data["counts"]["ro"] = 2
        self.send("2026-12-25")
        self.assertIn("较12-24播报 +2", str(self.sender.call_args.args[2]))
        self.assertEqual(self.sender.call_args.args[1], "group")
        self.assertNotEqual(self.sender.call_args_list[0].args[-1], self.sender.call_args.args[-1])

    def test_reject_retry_reuses_day_and_unknown_stops(self):
        self.sender.side_effect = [DefiniteFailure("declined"), TimeoutError()]
        with self.assertRaises(DefiniteFailure):
            self.send()
        self.data["counts"]["en"] = 4
        with self.assertRaises(DeliveryUnknown):
            self.send()
        with self.assertRaises(DeliveryUnknown):
            self.send()
        self.assertEqual(self.sender.call_count, 2)
        self.assertEqual(*self.sender.call_args_list)

    def test_total_vs_language(self):
        self.data["counts"] = {"en": 8, "ro": 2}
        text = str(make_card("today", self.plan, self.data))
        self.assertIn("总量已达标", text)
        self.assertIn("分语言共缺 2", text)
        self.assertNotIn("还需新建", text)
        self.data["counts"] = self.plan["targets"]
        self.assertIn("各语言目标均已达成", str(make_card("today", self.plan, self.data)))

    def test_no_false_zero(self):
        self.data = None
        self.send()
        self.assertIn("进度暂缺", str(self.sender.call_args.args[2]))
        self.data = dict(counts={"ro": 4}, defaults=0, excluded=0)
        self.send("2026-12-25")
        self.assertIn("较启动时 +2", str(self.sender.call_args.args[2]))


if __name__ == "__main__":
    unittest.main()
