"""Offline notification tests with the actual store and no network."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "features"))
from ai_video_editing.runtime import owner
from clip_batches.store import Store
from clip_batches.review_notice import Ledger, notify, GROUP_SECONDS


class Refusal(Exception):
    uncertain = False
    retryable = True


class Notices(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.store = Store(Path(root.name) / "db", None)
        self.ledger = Ledger(self.store.path)
        self.send = Mock(return_value=dict(message_id="om_123"))
        self.clock = 1000
        self.add("b1", "requester")

    def add(self, bid, uid, mode="review"):
        actor = dict(tenant_key="tenant", user_id=uid, admin=False)
        with self.store.db(True) as db:
            db.execute("INSERT INTO batches VALUES(?,?,?,?,?,?,?,?)",
                       (bid, owner(actor), json.dumps(actor), json.dumps(dict(intake=mode, name="template")),
                        "2026-12-28 08:30", bid, "", bid))
            db.execute("INSERT INTO targets(id,batch,target,done) VALUES(?,?,?,1)", (bid, bid, "{}"))

    def output(self, oid, batch="b1", intake="review", status="ready"):
        with self.store.db(True) as db:
            db.execute("INSERT INTO outputs(id,target,output,intake) VALUES(?,?,?,?)",
                       (oid, batch, json.dumps(dict(status=status)), intake))

    def tick(self):
        return notify(self.ledger, self.send, lambda: self.clock)

    def states(self):
        with self.store.db() as db:
            return [tuple(x) for x in db.execute(
                "SELECT output_id,state,message_id FROM review_notice ORDER BY output_id")]

    def test_only_ready_review_and_one_message_per_group(self):
        self.add("b2","someone-else","auto")
        self.output("a")
        self.output("b")
        self.output("c", "b2", "pending")
        self.output("d", "b2")
        self.output("e", status="failed")
        self.tick()
        args = self.send.call_args.args
        self.assertEqual(args[:2], ("user_id", "requester"))
        self.assertIn("2 条", args[2])
        self.assertIn("/clip-batches.html#task/b1", args[2])
        self.assertTrue(1 <= len(args[3]) <= 50)
        self.store = Store(self.store.path, None)
        self.ledger = Ledger(self.store.path)
        self.assertFalse(self.tick())
        self.assertEqual(self.states(), [("a","sent","om_123"),("b","sent","om_123")])
        self.output("f")
        self.tick()
        self.assertNotEqual(args[3], self.send.call_args.args[3])
        self.assertIn("1 条",self.send.call_args.args[2])

    def test_render_settling_and_early_approval(self):
        self.output("a")
        self.output("b", intake="", status="running")
        self.assertFalse(self.tick())
        with self.store.db(True) as db:
            db.execute("UPDATE outputs SET intake='pending' WHERE id='a'")
            db.execute("UPDATE outputs SET intake='review',output=? WHERE id='b'",
                       (json.dumps(dict(status="ready")),))
        self.assertTrue(self.tick())
        self.assertIn("1 条", self.send.call_args.args[2])
        self.assertEqual(self.states()[0][1], "withdrawn")

    def test_partial_stall_rechecks(self):
        self.output("a")
        with self.store.db(True) as db:
            db.execute("UPDATE targets SET done=0")
        self.assertFalse(self.tick())
        self.clock += GROUP_SECONDS
        self.assertTrue(self.tick())

    def test_unconfirmed_never_replayed_and_other_user_progresses(self):
        self.add("b2", "other")
        self.output("a")
        self.output("b", "b2")
        self.send.side_effect = [TimeoutError(), dict(message_id="om_789")]
        self.assertTrue(self.tick())
        self.assertTrue(self.tick())
        self.clock += 86400
        self.assertFalse(self.tick())
        self.assertEqual(self.send.call_args.args[1], "other")
        self.assertEqual(self.states(), [("a","unknown",""),("b","sent","om_789")])

    def test_retry_only_explicit_failure(self):
        self.output("a")
        self.send.side_effect = [Refusal(), {}]
        self.assertTrue(self.tick())
        self.assertFalse(self.tick())
        self.clock += 60
        self.assertTrue(self.tick())
        self.assertEqual(self.send.call_args_list[0], self.send.call_args_list[1])
        self.assertEqual(self.states(), [("a","unknown","")])

    def test_bad_identity_is_local(self):
        self.output("a")
        with self.store.db(True) as db:
            db.execute("UPDATE batches SET owner='wrong'")
        self.tick()
        self.send.assert_not_called()
        self.assertEqual(self.states(), [("a","failed","")])

    def test_crash_intent_held(self):
        self.output("a")
        self.send.side_effect = SystemExit()
        with self.assertRaises(SystemExit):
            self.tick()
        self.assertFalse(self.tick())
        self.assertEqual(self.states(), [("a","unknown","")])
