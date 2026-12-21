import asyncio
from collections import Counter
from contextlib import closing
import gzip
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import time
import unittest

from features.tt_assignment.selection import Usage, choose
from features.tt_assignment.service import Service, Generation

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ops/tt-assignment"))
import bindings
import paid
import published


def channel(key, lang="en", points=0, cents=10000):
    return dict(
        asset_id=key,
        bc_id="789012345678901234" + key,
        channel="channel-" + key,
        language=lang,
        cents=cents,
        branches={"female": {"revenge": points}} if points else {},
    )


FACTS = {
    "a": ["en", "female", ["revenge"]],
    "b": ["en", "female", ["revenge", "thriller"]],
    "c": ["es", "female", ["revenge"]],
    "d": ["en", "male", ["horror"]],
    "e": ["", "", []],
}


class Ranking(unittest.TestCase):
    def test_low_evidence_does_not_dominate(self):
        ch = [channel("1", points=10000, cents=8), channel("2", points=5000)]
        self.assertEqual(choose(["a"], FACTS, ch)[0][0]["asset_id"], "2")
        self.assertEqual(choose(["a"], FACTS, ch[:1])[0][0]["asset_id"], "1")

    def test_first_small_income_keeps_matching_trial(self):
        thin = channel("1", points=10000, cents=8)
        other = channel("3", points=1, cents=6)
        other["branches"] = {"male": {"horror": 10000}}
        ch = [thin, channel("2", points=8500), other]
        rows, stages = choose(["a"] * 20, FACTS, ch)
        self.assertEqual(Counter(r["asset_id"] for r in rows), {"1": 2, "2": 18})
        self.assertEqual(stages.count("trial"), 2)
        thin["paid_spend"] = 1000
        self.assertNotIn("trial", choose(["a"] * 20, FACTS, ch)[1])

    def test_cross_request_near_best_and_trial(self):
        ch = [
            channel("1", points=6000),
            channel("2", points=5500),
            channel("3", points=2000),
            channel("4"),
            channel("5"),
            channel("6", "es"),
        ]
        usage = Usage()
        selected = Counter()
        for i in range(100):
            r, s = choose(["a"], FACTS, ch, usage)
            self.assertEqual(s, ["trial" if i % 10 == 9 else "profile"])
            selected[r[0]["asset_id"]] += 1
        self.assertEqual(selected, {"1": 45, "2": 45, "4": 5, "5": 5})
        ch.append(channel("7"))
        self.assertEqual(choose(["d"], FACTS, ch, usage)[0][0]["asset_id"], "7")

    def test_multi_queue_and_fallback(self):
        ch = [channel("1", points=6000), channel("2"), channel("3", "es")]
        usage = Usage()

        def pick(ids):
            return choose(ids, FACTS, ch, usage, single_asset=True)

        self.assertEqual(pick(["a", "b", "a"])[1], ["profile"] * 3)
        self.assertEqual(sum(usage.loads.values()), 1)
        self.assertEqual([r["asset_id"] for r in pick(["a", "c"])[0]], [None, None])
        self.assertEqual([r["asset_id"] for r in pick(["a", "d"])[0]], ["2", "2"])
        ch.pop(1)
        self.assertEqual(pick(["a", "d"])[1], ["no_common_profile"] * 2)

    def test_paid_match_independent_of_organic(self):
        c = channel("1", "es")
        c["paid"] = {"female": {"revenge": 5000}}
        self.assertEqual(choose(["c"], FACTS, [c, channel("2", "es")])[1], ["profile"])


class Assets(unittest.TestCase):
    def test_members(self):
        status = [dict(channel_id=k, username="@user" + k, backend_authorized=k != "b") for k in "abc"]
        ok, issues = bindings.eligible_members(set("abcd"), {"a": ("en", 0)}, status)
        self.assertEqual(ok, {"c": "userc"})
        self.assertEqual(issues, {"a": "disabled", "b": "backend_unavailable", "d": "backend_unavailable"})

    def test_missing_name_requires_live_and_recent_proof(self):
        act = {("bc", "1"): "label"}
        item = dict(
            display_name="Label",
            identity_authorized_bc_id="bc",
            username="@Alice",
            available_status="AVAILABLE",
        )
        ids = [item]

        def check(labels, previous, now=1000, live=None):
            return bindings.reconcile(
                "bc", act, {"1": {}} if live is None else live, labels, ids, previous, now
            )[0]

        prior = {"1": check({"1": {"label"}}, {})["alice"]}
        self.assertEqual(prior["1"]["bc_id"], "bc")
        self.assertFalse(check({}, {}))
        cached = check({}, prior, 2000)["alice"]
        self.assertEqual(cached["bc_id"], "bc")
        self.assertTrue(cached["cached_name"])
        self.assertEqual(cached["verified"], 1000)
        self.assertFalse(check({}, prior, 1000 + bindings.NAME_GRACE + 1))
        self.assertFalse(check({}, prior, live={}))
        self.assertFalse(check({}, prior, live={"1": {"ad_creation_eligible": False}}))
        self.assertFalse(check({"1": {"label", "renamed"}}, prior))
        self.assertFalse(check({"1": {"label"}, "2": {"label"}}, prior, live={"1": {}, "2": {}}))
        self.assertFalse(check({}, prior, live={"1": {"tt_asset_handle": "changed"}}))
        item["available_status"] = "UNAVAILABLE"
        self.assertFalse(check({}, prior))
        item["available_status"] = "AVAILABLE"
        ids.append(dict(item, username="another"))
        self.assertFalse(check({}, prior))
        ids.pop()
        act.clear()
        self.assertFalse(check({"1": {"label"}}, prior))


class Paid(unittest.TestCase):
    def test_product_membership_is_exact_and_bc_scoped(self):
        rows = [dict(asset="1", bc=str(i), apps=v)
                for i, v in enumerate(["1479", " 979, 1479 ,1480", "11479", "14790", None, "", "979"])]
        self.assertEqual(bindings.dramawave_assets(rows), {("0", "1"), ("1", "1")})

    def test_verified_advertiser_identity_only(self):
        ch = dict(asset_id="1", proof=bindings.proof("bc", "1", "alice", "same name"))
        ident = dict(identity_type="BC_AUTH_TT", identity_id="id", identity_authorized_bc_id="bc",
                     display_name="Same name", username="@Alice")
        ad = dict(ad_id="10", advertiser_id="7", campaign_id="8", identity_type="BC_AUTH_TT", identity_id="id")
        keys = {("10", "7", "8"), ("11", "7", "8"), ("12", "7", "8"), ("13", "7", "8")}

        class Client:
            def pages(self, route, key, **params):
                if route == "identity/get/":
                    return [ident, dict(ident, identity_id="other", username="Eve")]
                assert json.loads(params["filtering"]) == {
                    "ad_ids": ["10", "11", "12", "13"], "primary_status": "STATUS_ALL"
                }
                return [ad, dict(ad, ad_id="11", campaign_id="9"), dict(ad, ad_id="12", identity_id="other"),
                        dict(ad, ad_id="13", identity_authorized_bc_id="unrelated")]

        by_user = {("bc", "alice"): ch}
        result, stats = published._account(Client(), "7", keys, by_user)
        self.assertEqual(result, {("10", "7", "8"): "1"})
        self.assertEqual(stats["not_returned"], 1)
        self.assertEqual(stats["unverified_or_outside_pool"], 2)
        self.assertFalse(published._identities([ident, dict(ident, username="eve")], by_user))

    def test_one_failed_account_does_not_erase_another(self):
        class Client:
            def close(self):
                pass

            def pages(self, route, key, **params):
                if params["advertiser_id"] == "9":
                    raise RuntimeError("account_down")
                if route == "identity/get/":
                    return [dict(identity_type="BC_AUTH_TT", identity_id="uuid", identity_authorized_bc_id="bc",
                                 display_name="name", username="alice")]
                return [dict(ad_id="10", advertiser_id="7", campaign_id="8", identity_type="BC_AUTH_TT",
                             identity_id="uuid")]

        ch = dict(asset_id="1", proof=bindings.proof("bc", "1", "alice", "name"))
        stats = Counter()
        keys = [("10", "7", "8"), ("10", "9", "8")]
        self.assertEqual(published.resolve(keys, {("bc", "alice"): ch}, Client, stats), {keys[0]: "1"})
        self.assertEqual(stats["identity_read_failed"], 1)

    def test_exact_joins(self):
        class Reader:
            def query(self, qs, timeout):
                self.asserts = qs
                if "template_queue" in qs[0]:
                    assert "identity_id" not in qs[0] and "profile_identity" not in qs[0]
                    return [
                        dict(q=i, name="L", src=src, created=ts)
                        for i, src, ts in [(1, "1", 100), (2, "1,2", 101), (3, "1", 10), (4, "3", 200)]
                    ]
                if "ads_source" in qs[0]:
                    return [
                        dict(id=1, cid="A", lang="en"),
                        dict(id=2, cid="B", lang="en"),
                        dict(id=3, cid="C", lang="es"),
                    ]
                if "auto_created" in qs[0]:
                    assert "IN (1,3)" in qs[0]
                    return [dict(q=q, aid=a, acc="7", campaign="8", source="1")
                            for q, a in [(1, 10), (1, 11), (1, 12), (3, 13), (1, 14)]]
                return [dict(aid=a, acc=acc, campaign="8", spend=10.1, pay=4.5)
                        for acc in ("7", "9") for a in range(10, 15)]

        def resolve(keys, stats):
            self.assertEqual(set(keys), {(str(a), "7", "8") for a in range(10, 15)})
            return {(str(a), "7", "8"): k for a, k in [(10, "123"), (11, "456"), (13, "123"), (14, "999")]}

        stats = Counter()
        facts = paid.source_rows(Reader(), [dict(asset_id=k, language="en", since=50)
                                             for k in ("123", "456")], resolve, stats)
        self.assertEqual(facts, {(k, "A", "en"): {"spend": 1010, "value": 450, "ads": 1}
                                 for k in ("123", "456")})
        self.assertEqual(stats, dict(spending=5, attributed=2, unresolved=2, outside_language_or_period=1))
        profiles = paid.profiles(facts, {("A", "en"): dict(audience="female", themes=["rev", "love"])})
        self.assertGreater(profiles["123"]["paid"]["female"]["rev"], 0)
        facts["123", "A", "en"]["value"] = 0
        self.assertFalse(paid.profiles(facts, {})["123"]["paid"])

    def test_stale_or_rebound_paid_not_reused(self):
        now = 100000

        def cached(proof, at, source=paid.SOURCE):
            ch = dict(channel("1"), proof=proof, since=1)
            prior = dict(ch, proof="ok", paid={"male": {"test": 200}})
            paid.enrich(None, [ch], None, dict(channels=[prior], paid_at=at, paid_source=source), now)
            return ch.get("paid")

        self.assertTrue(cached("ok", now - 1))
        self.assertFalse(cached("ok", now - 1, None))
        self.assertFalse(cached("changed", now - 1))
        self.assertFalse(cached("ok", now - paid.MAX_AGE - 1))


class Receipts(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.path = self.root / "accounts.gz"
        self.snapshot = dict(
            format=1,
            portrait="qa",
            warm=FACTS,
            aliases={},
            themes={},
            directions=[],
            channels=[channel("1", points=9000), channel("2"), channel("3")],
        )
        self.path.write_bytes(self.pack())
        self.app = Service(self.root, self.path)
        self.addCleanup(self.app.close)

    def pack(self):
        return gzip.compress(json.dumps(self.snapshot).encode())

    async def submit(self, i=0, ids=None, **kwargs):
        b = dict(external_task_id="x" + str(i), drama_ids=ids or ["a"], **kwargs)
        return await self.app.submit(json.dumps(b).encode(), "request", time.monotonic() + 12)

    async def test_atomic_concurrency_replay_restart(self):
        calls = await asyncio.gather(*(self.submit(reuse_result=True) for i in range(12)))
        self.assertEqual({c for c, r in calls}, {200})
        self.assertEqual(len({r["task_id"] for c, r in calls}), 1)
        self.assertEqual(set(calls[0][1]), {"task_id", "results"})
        self.assertEqual(calls[0][1]["results"], [
            {"drama_id": "a", "asset_id": "1", "bc_id": "7890123456789012341"}
        ])
        calls = await asyncio.gather(*(self.submit(i, include_details=True) for i in range(1, 40)))
        self.assertEqual(Counter(r["results"][0]["stage"] for c, r in calls), {"trial": 4, "profile": 35})
        with closing(sqlite3.connect(self.app.db)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM receipts").fetchone()[0], 40)
        other = Service(self.root, self.path)
        self.addCleanup(other.close)
        self.app = other
        self.assertEqual((await self.submit(reuse_result=True))[1]["results"][0]["bc_id"], "7890123456789012341")
        self.snapshot["channels"].pop(0)
        other.current = Generation(self.pack())
        self.assertEqual((await self.submit(reuse_result=True))[0], 409)

    async def test_shared_pair_persisted_and_rebound(self):
        opts = dict(ids=["a", "b", "a"], single_asset=True, reuse_result=True)
        status, first = await self.submit(**opts)
        self.assertEqual(status, 200)
        self.assertEqual(first["results"], [
            dict(drama_id=cid, asset_id="1", bc_id="7890123456789012341") for cid in opts["ids"]
        ])
        with closing(sqlite3.connect(self.app.db)) as db:
            self.assertEqual(json.loads(db.execute("SELECT results FROM receipts").fetchone()[0]), first["results"])
        _, again = await self.submit(**opts, include_details=True)
        self.assertEqual(again["task_id"], first["task_id"])
        self.assertEqual(again["results"], [dict(r, stage="profile", language="en") for r in first["results"]])
        self.snapshot["channels"][0]["bc_id"] = "999"
        self.app.current = Generation(self.pack())
        self.assertEqual(await self.submit(**opts), (409, {"error": "assignment_no_longer_available"}))

    async def test_legacy_receipt_enriched_without_rewrite(self):
        opts = dict(ids=["a", "e"], reuse_result=True)
        _, first = await self.submit(**opts)
        legacy = json.dumps([dict(drama_id=r["drama_id"], asset_id=r["asset_id"]) for r in first["results"]])
        with closing(sqlite3.connect(self.app.db)) as db:
            db.execute("UPDATE receipts SET results=?", (legacy,))
            db.commit()
            self.assertEqual(await self.submit(**opts), (200, first))
            self.assertEqual(db.execute("SELECT results FROM receipts").fetchall(), [(legacy,)])

    async def test_incomplete_bc_does_not_break_other_channels(self):
        del self.snapshot["channels"][0]["bc_id"]
        with self.assertLogs("features.tt_assignment.service", level="WARNING"):
            self.app.current = Generation(self.pack())
        status, response = await self.submit()
        self.assertEqual(status, 200)
        result = response["results"][0]
        self.assertIn(result["asset_id"], ("2", "3"))
        self.assertEqual(result["bc_id"], "789012345678901234" + result["asset_id"])
        self.snapshot["channels"] = self.snapshot["channels"][:1]
        self.path.write_bytes(self.pack())
        with self.assertLogs("features.tt_assignment.service", level="WARNING"):
            self.app.refresh()
        self.assertEqual(len(self.app.current.channels), 2)

    async def test_default_and_validation(self):
        self.assertNotEqual((await self.submit())[1]["task_id"], (await self.submit())[1]["task_id"])
        self.assertEqual((await self.submit(reuse_result="true"))[0], 400)
        self.assertEqual((await self.submit(ids=["a"] * 101))[0], 400)
        rows = (await self.submit(ids=["a", "d", "e"], include_details=True))[1]["results"]
        self.assertEqual([r["stage"] for r in rows], ["profile", "empty_profile", "unknown_language"])
        for r in rows[:2]:
            self.assertEqual(r["bc_id"], "789012345678901234" + r["asset_id"])
        self.assertIsNone(rows[-1]["asset_id"])
        self.assertIsNone(rows[-1]["bc_id"])
        mixed = (await self.submit(ids=["a", "c"], single_asset=True))[1]["results"]
        self.assertEqual(mixed, [dict(drama_id=cid, asset_id=None, bc_id=None) for cid in ("a", "c")])
        self.app.current = None
        self.assertEqual((await self.submit())[0], 503)
