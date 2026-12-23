"""Exercise the real V2 listener on loopback against a disposable HK copy pool."""
import asyncio
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from features.drama_ad_copy import api, sync
from features.fb_page_assignment_v2 import server


def request(items, platform="fb", **extra):
    data = dict(product_id=1479, platform=platform, items=items)
    data.update(extra)
    return json.dumps(data).encode()


ITEM = {"content_id": "Ab12"}
FB = [{"title": "The first choice", "body": "Jane chose revenge."},
      {"title": "The next move", "body": "Jane took back the crown."}]
TT = [{"title": "A queen returns", "body": "The palace is waiting."}]


class AdCopyHTTP(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "local.db"
        self.db = sync.local(self.path)
        self.addCleanup(self.db.close)
        with self.db:
            self.db.executemany("INSERT INTO local_pool VALUES (?,?,?,?,?,?)", [
                ("Ab12", "en", "Jane Returns", json.dumps(FB), json.dumps(TT), 1),
                ("Es23", "es", "La reina", "[]", "[]", 2),
            ])
        for mod, key, value in [(api, "HK", self.path), (server, "log", Mock())]:
            change = patch.object(mod, key, value)
            change.start()
            self.addCleanup(change.stop)
        self.sources = Mock()
        self.sources.allows.return_value = True
        self.page = Mock()
        self.token = "x" * 32
        self.endpoint = server.Endpoint(self.page, self.token, self.sources, relay_tt=True)
        self.listener = await asyncio.start_server(self.endpoint.serve, "127.0.0.1", 0)
        self.port = self.listener.sockets[0].getsockname()[1]

    async def asyncTearDown(self):
        self.listener.close()
        await self.listener.wait_closed()
        if self.endpoint.clients:
            await asyncio.gather(*tuple(self.endpoint.clients))
        self.page.submit.assert_not_called()
        self.page.notify.assert_not_called()

    async def send(self, body, *, token=None, method=b"POST"):
        reader, writer = await asyncio.open_connection("127.0.0.1", self.port)
        try:
            auth = self.token if token is None else token
            writer.write(method + b" " + api.ROUTE + b" HTTP/1.1\r\nHost: localhost\r\n"
                         b"Connection: close\r\nAuthorization: Bearer " + auth.encode()
                         + b"\r\nContent-Type: application/json\r\nContent-Length: "
                         + str(len(body)).encode() + b"\r\n\r\n" + body)
            await writer.drain()
            response = await asyncio.wait_for(reader.read(), 5)
        finally:
            writer.close()
            await writer.wait_closed()
        headers, data = response.split(b"\r\n\r\n", 1)
        self.assertIn(b"cache-control: no-store", headers.lower())
        return int(headers.split()[1]), json.loads(data)

    async def test_authorization_and_size_before_lookup(self):
        raw = request([ITEM])
        with patch.object(api, "submit") as submit:
            self.sources.allows.return_value = False
            self.assertEqual((await self.send(raw))[0], 403)
            self.sources.allows.return_value = True
            self.assertEqual((await self.send(raw, token="invalid"))[0], 401)
            self.assertEqual((await self.send(raw, method=b"GET"))[0], 405)
            self.assertEqual((await self.send(b"x" * 65537))[0], 413)
            submit.assert_not_called()

    async def test_bad_contract(self):
        for raw in (b"\xff", b"{", b"null", request([ITEM], product_id=1479.0),
                    request([ITEM], product_id=979), request([ITEM], "x"),
                    request([]), request([ITEM] * 101), request([ITEM], external_task_id="\n")):
            with self.subTest(raw=raw[:70]):
                self.assertEqual((await self.send(raw))[0], 400)
        self.assertEqual(self.db.execute("SELECT count(*) FROM misses").fetchone()[0], 0)

    async def test_mixed_results_remain_in_order_and_miss_once(self):
        items = [dict(ITEM, language="de"), {"content_id": "Es23"}, {"content_id": "ab12"},
                 None, dict(content_id="Es23", language="de", drama_name="Die Königin"), ITEM]
        with patch.object(api.random, "randrange", side_effect=[0, 1]):
            status, result = await self.send(request(items, external_task_id="batch1"))
        self.assertEqual(status, 200)
        self.assertEqual(result["external_task_id"], "batch1")
        rows = result["results"]
        self.assertEqual([r["source"] for r in rows],
                         ["ai", "template", "default", "default", "template", "ai"])
        for row in rows:
            if row["source"] == "ai":
                self.assertEqual(row["copy_source"], "ai")
            else:
                self.assertNotIn("copy_source", row)
                self.assertNotIn("copy_id", row)
        self.assertEqual([(r["title"], r["body"]) for r in (rows[0], rows[5])],
                         [(p["title"], p["body"]) for p in FB])
        self.assertEqual(rows[1]["title"], "La reina")
        self.assertEqual(rows[2]["body"], "DramaWave")
        self.assertEqual(rows[3]["reason"], "invalid_item")
        self.assertEqual(rows[4]["title"], "La reina")
        self.assertEqual([r["content_id"] for r in rows], ["Ab12", "Es23", "ab12", "", "Es23", "Ab12"])
        self.assertFalse(any("language" in r or "drama_id" in r for r in rows))
        await self.send(request(items))
        self.assertEqual(set(self.db.execute("SELECT drama_id,language FROM misses")),
                         {("Es23", "es"), ("ab12", "")})

    async def test_ambiguous_legacy_rows_or_unknown_id_never_guess_language(self):
        with self.db:
            self.db.execute("INSERT INTO local_pool VALUES (?,?,?,?,?,?)",
                            ("Ab12", "es", "La reina", json.dumps(FB), "[]", 3))
        items = [ITEM, {"content_id": "X", "drama_name": "Guess", "language": "en"},
                 {"content_id": "Es23", "drama_id": "Ab12"}]
        status, result = await self.send(request(items))
        self.assertEqual(status, 200)
        self.assertEqual([r["source"] for r in result["results"]], ["default", "default", "template"])

    async def test_v2_id_follows_content_across_reorder_without_changing_contract(self):
        a = dict(FB[0], edition=2)
        b = dict(a, body="¿Qué elegirá Jane?")
        c = dict(a, title="A different choice")
        pool = [a, b, c, FB[0]]

        async def draw(pairs):
            with self.db:
                self.db.execute("UPDATE local_pool SET fb=? WHERE drama_id='Ab12'", (json.dumps(pairs),))
            with patch.object(api.random, "randrange", side_effect=range(len(pairs))):
                status, result = await self.send(request([ITEM] * len(pairs)))
            self.assertEqual(status, 200)
            for row, pair in zip(result["results"], pairs):
                self.assertEqual(set(row), {"content_id", "source", "copy_source", "title", "body", "copy_id"})
                self.assertEqual(row["copy_source"], "ai")
                self.assertEqual((row["title"], row["body"]), (pair["title"], pair["body"]))
            return [row["copy_id"] for row in result["results"]]

        ids = await draw(pool)
        self.assertEqual(len(set(ids)), 4)
        for key in ids[:3]:
            self.assertRegex(key, r"^1479-Ab12-en-fb-v2-[0-9a-f]{20}$")
        self.assertEqual(ids[3], "1479-Ab12-en-fb-4")
        self.assertEqual(await draw(pool[::-1]), ["1479-Ab12-en-fb-1", *ids[2::-1]])

    async def test_selected_pair_owns_its_id_and_source_even_when_reordered(self):
        a = dict(FB[0], source="manual", copy_id="reviewed-C47", edition=2)
        b = dict(FB[1], source="s" * 64, copy_id="X" * 255)
        for pool in ([a, b], [b, a]):
            with self.db:
                self.db.execute("UPDATE local_pool SET fb=? WHERE drama_id='Ab12'", (json.dumps(pool),))
            items = [dict(ITEM, copy_id="caller-id", source="caller", copy_source="caller")] * 2
            with patch.object(api.random, "randrange", side_effect=[0, 1]):
                status, result = await self.send(request(items))
            self.assertEqual(status, 200)
            for pair, row in zip(pool, result["results"]):
                self.assertEqual(row, dict(ITEM, title=pair["title"], body=pair["body"], source="ai",
                                           copy_source=pair["source"], copy_id=pair["copy_id"]))

    async def test_invalid_metadata_uses_legacy_ids_without_losing_valid_copy(self):
        invalid = [None, "", "  ", 12, ["a"], "x\ny", "\ud800", "x" * 256]
        pool = [dict(TT[0], source=value, copy_id=value) for value in invalid]
        pool += [dict(TT[0], edition=2, source="manual", copy_id="\x00"),
                 dict(TT[0], source="s" * 65, copy_id="B7")]
        with self.db:
            self.db.execute("UPDATE local_pool SET tt=? WHERE drama_id='Ab12'", (json.dumps(pool),))
        with patch.object(api.random, "randrange", side_effect=range(len(pool))):
            status, result = await self.send(request([ITEM] * len(pool), "tt"))
        self.assertEqual(status, 200)
        rows = result["results"]
        for index, row in enumerate(rows[:-2], 1):
            self.assertEqual((row["source"], row["copy_source"]), ("ai", "ai"))
            self.assertEqual(row["copy_id"], f"1479-Ab12-en-tt-{index}")
        self.assertEqual(rows[-2]["copy_source"], "manual")
        self.assertRegex(rows[-2]["copy_id"], r"^1479-Ab12-en-tt-v2-[0-9a-f]{20}$")
        self.assertEqual((rows[-1]["copy_id"], rows[-1]["copy_source"]), ("B7", "ai"))

    async def test_legacy_id_keeps_original_position_after_skipping_bad_entries(self):
        pool = [None, {"title": "missing body"}, dict(TT[0], edition=2.0), dict(TT[0], edition="2")]
        with self.db:
            self.db.execute("UPDATE local_pool SET tt=? WHERE drama_id='Ab12'", (json.dumps(pool),))
        with patch.object(api.random, "randrange", side_effect=[0, 0, 0, 1]):
            status, result = await self.send(request([ITEM, ITEM], "tt"))
        self.assertEqual(status, 200)
        self.assertEqual([r["copy_id"] for r in result["results"]], ["1479-Ab12-en-tt-3", "1479-Ab12-en-tt-4"])

    async def test_parallel_full_batches_allow_unlimited_reuse(self):
        raw = request([ITEM] * 100, "tt")
        responses = await asyncio.gather(*(self.send(raw) for _ in range(8)))
        for status, payload in responses:
            self.assertEqual(status, 200)
            self.assertEqual(len(payload["results"]), 100)
            for row in payload["results"]:
                self.assertEqual((row["title"], row["body"]), (TT[0]["title"], TT[0]["body"]))
        self.assertEqual(self.db.execute("SELECT count(*) FROM misses").fetchone()[0], 0)

    async def test_busy_hint_writer_does_not_block_read(self):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            status, data = await self.send(request([{"content_id": "X"}, ITEM]))
        finally:
            self.db.rollback()
        self.assertEqual(status, 200)
        self.assertEqual([r["source"] for r in data["results"]], ["default", "ai"])

    async def test_damage_to_one_local_pool_does_not_block_other_dramas(self):
        items = [{"content_id": "Es23"}, ITEM]
        for bad in ("{", "[null]", '[{"title":"no body"}]'):
            with self.db:
                self.db.execute("UPDATE local_pool SET fb=? WHERE language='es'", (bad,))
            with self.subTest(bad=bad):
                status, result = await self.send(request(items))
                self.assertEqual(status, 200)
                bad_row, good_row = result["results"]
                self.assertIn(bad_row["source"], ("template", "default"))
                self.assertEqual(good_row["source"], "ai")

    async def test_invalid_unicode_does_not_poison_whole_response(self):
        items = [{"content_id": "\ud800"}, {"content_id": "\udfff"}, ITEM]
        status, result = await self.send(request(items))
        self.assertEqual(status, 200)
        self.assertEqual([r["source"] for r in result["results"]], ["default", "default", "ai"])

    async def test_unavailable_and_overdue_queries(self):
        with patch.object(api, "HK", self.path.with_name("absent.db")):
            status, payload = await self.send(request([ITEM]))
        self.assertEqual(status, 503)
        self.assertEqual(payload["error"], "ad_copy_unavailable")
        self.assertFalse(self.path.with_name("absent.db").exists())
        with patch.object(api, "select", side_effect=lambda *_: time.sleep(0.04)):
            status, _ = await api.submit(request([ITEM]), time.monotonic() - 1)
            self.assertEqual(status, 503)


if __name__ == "__main__":
    unittest.main()
