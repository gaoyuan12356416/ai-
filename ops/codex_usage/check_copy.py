"""Offline smoke checks for deployable RT paths. Never starts a provider or reads production data."""
import io
import json
from contextlib import closing
from pathlib import Path
import sqlite3
import sys
import tempfile
import time
from unittest.mock import patch, MagicMock
from types import SimpleNamespace

fb, tt, ad, report = map(lambda p: Path(p).resolve(), sys.argv[1:])
sys.path[:0] = [str(report), str(fb / "features")]
from features import codex_meter as m
from scripts import codex_project_usage as rpt
# Load runtime trees by path to avoid importing another branch's generator.
import importlib.util

def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    obj = importlib.util.module_from_spec(spec)
    sys.modules[name] = obj
    spec.loader.exec_module(obj)
    return obj


def simulate(gen, root, end):
    ev = [{"id": 1, "result": {}}, {"id": 2, "result": {"model": "test", "thread": {"id": "opaque"}}},
          {"id": 3, "result": {}},
          *[{"method": "thread/tokenUsage/updated", "params": {"tokenUsage": {"total": counters}}}
            for counters in (dict(inputTokens=90, cachedInputTokens=12, outputTokens=3), end)],
          {"method": "turn/completed", "params": {"turn": {"status": "completed"}}}]
    usage = {}
    fake = MagicMock(stdin=io.StringIO(), stdout=iter(map(json.dumps, ev)))
    with patch.object(gen.subprocess, "Popen", return_value=fake), patch.object(gen.store, "ROOT", root):
        gen._run_request("offline", "test", lambda _: None, usage, permit=SimpleNamespace(subprocess_options={}))
    return m.normalize(usage)


def check():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        m.LEDGERS = {k: root / (k + ".sqlite3") for k in m.LEDGERS}
        rpt.LEDGERS = m.LEDGERS
        rpt.DATA = root
        for path in m.LEDGERS.values():
            m.initialize(path)
        sys.modules["codex_meter"] = m
        sys.modules["features.codex_meter"] = m
        for label, parent in (("tt_runtime", tt), ("story_copy", fb)):
            load(label, parent / "features/story_copy/__init__.py")
            gen = load(label + ".generator", parent / "features/story_copy/generator.py")
            counts = dict(inputTokens=105, outputTokens=9, cachedInputTokens=80, reasoningOutputTokens=2)
            assert simulate(gen, root, counts) == (105, 80, 9, 2, 114)
            assert simulate(gen, root, dict(inputTokens=99, outputTokens=4)) == (99, None, 4, None, 103)
            assert simulate(gen, root, dict(counts, cachedInputTokens=0)) == (105, 0, 9, 2, 114)
            assert simulate(gen, root, dict(counts, cachedInputTokens=106))[1] is None
            assert simulate(gen, root, dict(counts, cachedInputTokens=True))[1] is None
        adgen = load("ad_runtime", ad / "features/drama_ad_copy/generator.py")
        seq = iter(range(1, 20))

        def provider(ins, body, emit, usage, **kw):
            usage.update(counts, _meter_thread="private-%d" % next(seq), model="test")
            emit({"id": "example"})

        def fail(*args, **kw):
            provider(*args, **kw)
            raise RuntimeError("test failure")

        result = []
        payload = {"dramas": ["this is never stored", "another"]}
        with patch.object(gen, "run_request", side_effect=provider):
            adgen._request(payload, result.append)
            assert result == [{"id": "example"}]
        with patch.object(gen, "run_request", side_effect=fail):
            try:
                adgen._request({}, result.append)
            except RuntimeError:
                pass
            else:
                raise AssertionError("lost provider error")
        with patch.object(gen, "run_request", side_effect=gen.provider_gate.Deferred(0, "busy")):
            try:
                adgen._request({}, result.append)
            except gen.provider_gate.Deferred:
                pass
            else:
                raise AssertionError("lost defer")
        with patch.dict(m.LEDGERS, {"ad": root / "missing.sqlite"}), patch.object(gen, "run_request", side_effect=provider):
            adgen._request(payload, result.append)
        assert len(result) == 3
        assert b"this is never stored" not in m.LEDGERS["ad"].read_bytes()
        assert b"private-" not in m.LEDGERS["ad"].read_bytes()

        def plan(_db, rows, extract, **kw):
            extract("rules", "no-content", lambda _: None)
            return rows

        with patch.object(gen.store, "connection", return_value=MagicMock()), \
                patch.object(gen.story_angles, "assign", side_effect=plan), \
                patch.object(gen, "run_request", side_effect=provider), patch.object(gen, "prompt", return_value=""):
            usage = {}
            gen.run([dict(key="row", _angle_batch=100)], lambda _: None, usage)
            assert usage["planning_calls"] == 1 and usage["inputTokens"] == 210 and usage["outputTokens"] == 18
        with patch.object(gen.store, "connection", return_value=MagicMock()), \
                patch.object(gen.story_angles, "assign", side_effect=plan), \
                patch.object(gen, "run_request", side_effect=gen.provider_gate.Deferred(1, "spacing")):
            try:
                gen.run([dict(key="row", _angle_batch=125)], lambda _: None, {})
            except gen.provider_gate.Deferred:
                pass
        with closing(sqlite3.connect(m.LEDGERS["story"])) as db:
            assert db.execute("SELECT count(*) FROM usage_event").fetchone()[0] == 2
        # Earlier legacy batch, metered batch, mismatch, range boundary.
        (root / "story-copy").mkdir()
        start = time.time()
        with closing(sqlite3.connect(root / "story-copy/captions.sqlite3")) as db, db:
            db.execute("CREATE TABLE batches(id, input_tokens, output_tokens, calls, finished)")
            db.executemany("INSERT INTO batches VALUES(?,?,?,?,?)", [
                (99, 12, 2, 1, start-60), (100, 210, 18, 2, start),
                (101, 11, 2, 1, start+1), (102, 21, 2, 1, start+2)])
        for _ in range(2):
            m.record("story", "draft", "test", "ok", usage=dict(counts, _meter_thread="other"), ref=101)
            m.record("tt", "primary", "test", "ok", usage=dict(counts, _meter_thread="tt-test"), ref="slot")
        r = rpt.Report(start-100, start+2)
        r.story()
        r.ledger("ad")
        with patch.object(r, "business_refs", return_value=[m.digest("slot")]):
            r.ledger("tt")
        obj = r.result()
        assert obj["total_tokens"] == 255 + 228 + 114 and not obj["warnings"], obj
        items = {r["project"]: r for r in obj["projects"]}
        x = items[rpt.COPY]
        assert (x["cached_input"], x["cached_input_known"], x["cache_records"], x["cache_missing_records"],
                x["unmatched_receipts"]) == (None, 160, 1, 2, 1), x
        assert x["stage_tokens"] == {"plan": 114, "draft": 114}, x
        y = items[rpt.NAMES["ad"]]
        assert y["outcomes"] == {"ok": 1, "error": 1} and y["cached_input"] == 160, y
        assert y["stage_tokens"] == {"single": 114, "multi": 114}
        t = items[rpt.NAMES["tt"]]
        assert (t["uncached_input_known"], t["reasoning_tokens_known"], t["cache_rate_percent"]) == (25, 2, 76.1905), t
        r = rpt.Report(start, start+1)
        r.story()
        assert r.result()["projects"][0]["cached_input"] == 160
        with patch.dict(m.LEDGERS, {"story": root / "absent.sqlite3"}):
            r = rpt.Report(start, start+1)
            r.story()
            assert r.result()["total_tokens"] == 228 and r.issues
        print("Offline provider, planning, deferral, ad receipt, TT, missing coverage and report checks passed.")


if __name__ == "__main__":
    check()
