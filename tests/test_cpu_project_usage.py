"""Isolated fixture tests. No provider calls or production stores."""
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from features import codex_meter as meter
from features.tt_promotion import pub_copy
from features.youtube_auto_publish import worker_runtime as cover
from features.story_copy import generator, provider_gate, store
from scripts import codex_project_usage as report


def events(thread="thread-1"):
    return "\n".join(json.dumps(x) for x in [
        {"type":"thread.started", "thread_id":thread},
        {"type":"item.completed", "usage":{"input_tokens":10000}, "text":"sensitive material"},
        {"type":"turn.completed", "usage":{"input_tokens":200, "cached_input_tokens":165,
                                          "output_tokens":12, "reasoning_output_tokens":7}}])


class UsageTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        mapping = {k:self.root/(k+".sqlite3") for k in meter.LEDGERS}
        for target in (patch.dict(meter.LEDGERS, mapping), patch.object(store, "DB", self.root/"absent"),
                       patch.object(report, "DATA", self.root)):
            target.start()
            self.addCleanup(target.stop)
        for p in mapping.values():
            meter.initialize(p)

    def rows(self, key):
        with closing(sqlite3.connect(meter.LEDGERS[key])) as db:
            return db.execute("SELECT stage,outcome,input_tokens,cached_input_tokens,output_tokens,"
                              "reasoning_tokens,total_tokens FROM usage_event ORDER BY rowid").fetchall()

    def test_concurrent_and_duplicate(self):
        def write(i):
            meter.record("youtube","cover","model","ok",stdout=events("id-%d" % (i%12)).encode())
        with ThreadPoolExecutor(max_workers=5) as pool:
            list(pool.map(write, range(30)))
        self.assertEqual(self.rows("youtube"), [("cover","ok",200,165,12,7,212)]*12)
        self.assertNotIn(b"sensitive material", meter.LEDGERS["youtube"].read_bytes())

    def test_unknown_and_later_receipt(self):
        meter.record("mobo","cut","m","timeout",stdout=events().splitlines()[0])
        self.assertIsNone(self.rows("mobo")[0][-1])
        meter.record("mobo","cut","m","ok",stdout=events())
        self.assertEqual([r[-1] for r in self.rows("mobo")],[212])

    def test_cover_subprocess_and_title_exclusion(self):
        cmd = [sys.executable,"-c","import sys;sys.stdin.read();print("+repr(events())+")","--json","-m","model"]
        for suffix in [[],["--image","local"]]:
            res = cover.run_generator(cmd+suffix,input="example",env=os.environ.copy(),timeout=10)
            self.assertEqual(res.returncode, 0)
            self.assertEqual(res.stdout.strip(),events())
        self.assertEqual(len(self.rows("youtube")), 1)
        with self.assertRaises(cover.GeneratorCancelled):
            cover.run_generator(cmd+["--image","x"],input="",env={},timeout=2,should_cancel=lambda:True)
        self.assertEqual(len(self.rows("youtube")),1)

    def test_cover_failure_is_counted_before_validation(self):
        cmd = [sys.executable, "-c", "import sys;print("+repr(events())+");sys.exit(1)", "--json","--image","x"]
        res = cover.run_generator(cmd,input="",env=os.environ.copy(),timeout=5)
        self.assertEqual(res.returncode, 1)
        self.assertEqual(self.rows("youtube")[0][1:], ("error",200,165,12,7,212))

    def test_cover_timeout_keeps_partial_stdout(self):
        cmd = ["codex", "--json", "--image", "img"]
        with patch.object(cover.subprocess, "Popen") as proc, patch.object(cover,"_process_tree",return_value={}), \
             patch.object(cover, "_stop_generator"), self.assertRaises(subprocess.TimeoutExpired) as err:
            proc.return_value.__enter__.return_value.communicate.return_value=(events(), "")
            cover.run_generator(cmd, input="", env={}, timeout=0)
        self.assertEqual(err.exception.output, events())
        self.assertEqual(self.rows("youtube")[0][1], "timeout")

    def tt(self, provider):
        f = dict(key="request", language="en", facts={"material":"A story"}, title="Example")
        with patch.object(generator,"run_request",side_effect=provider), \
             patch.object(pub_copy,"render_ai_caption", return_value="draft"), \
             patch.object(pub_copy,"localized_caption",return_value="final"):
            return pub_copy.generate(f)

    def test_tt_fallback_distinct_receipts(self):
        def provider(ins, data, emit, usage, model=None):
            self.assertFalse(usage)
            if not model:
                usage.update(inputTokens=190,outputTokens=14,model="primary")
                raise generator.ProviderError("capacity", {"code":"server_overloaded"})
            usage.update(inputTokens=18,outputTokens=2,model=model)
            emit({"candidates":[{}]})
        with patch.object(generator,"CAPACITY_FALLBACK_MODEL","fallback",create=True):
            self.assertEqual(self.tt(provider),"final")
        self.assertEqual([(r[0],r[1],r[-1]) for r in self.rows("tt")],
                         [("primary","error",204),("fallback","ok",20)])

    def test_local_gate_not_metered(self):
        with self.assertRaises(pub_copy.RateLimited):
            self.tt(provider_gate.Deferred(time.time()+1,"spacing"))
        self.assertEqual(self.rows("tt"), [])

    def test_db_failure_does_not_fail_generation(self):
        def provider(ins, data, emit, usage, **kwargs):
            usage.update(inputTokens=18,outputTokens=2)
            emit({"candidates":[{}]})
        with patch.dict(meter.LEDGERS, {"tt":self.root/"missing.sqlite"}),self.assertLogs(level="WARNING"):
            self.assertEqual(self.tt(provider), "final")
            self.assertFalse((self.root/"missing.sqlite").exists())

    def test_unavailable_directory_is_nonblocking(self):
        with patch.dict(meter.LEDGERS, {"youtube":self.root/"not_there.sqlite"}), self.assertLogs(level="WARNING") as log:
            meter.record("youtube","cover","m","ok",stdout=events())
        self.assertIn("OperationalError",log.output[0])

    def test_cross_day_and_noop(self):
        p = self.root/"session.jsonl"
        with p.open("w", encoding="utf8") as f:
            print('{"type":"session_meta"}',file=f)
            for i,n in enumerate([100,200,200,301,999]):
                obj = dict(timestamp=f"2026-12-17T16:00:0{i}.010Z",type="event_msg",
                           payload=dict(type="token_count",info=dict(total_token_usage={"total_tokens":n})))
                print(json.dumps(obj),file=f)
                print("x"*280000,file=f)
        start = report.instant("2026-12-18T00:00:01")
        self.assertEqual(report.thread_delta(p,start,start+3)["total_tokens"],201)

    def test_percentage_and_coverage(self):
        meter.record("tt","primary","test","ok",usage={"inputTokens":18,"outputTokens":2},ref="slot")
        meter.record("tt","primary","test","error",usage={},ref="another")
        r = report.Report(int(time.time())-5, int(time.time())+5)
        with patch.object(r, "business_refs", return_value=[meter.digest("slot"),meter.digest("legacy")]):
            r.ledger("tt")
        r.add("other", 80)
        r.add("unknown", None)
        data = r.result()
        self.assertEqual(data["total_tokens"],100)
        row = data["projects"][1]
        self.assertEqual((row["percent"],row["unmatched_receipts"],row["unknown"]), (20,1,1))
        self.assertIsNone(data["projects"][2]["percent"])

    def test_image_retries(self):
        p = self.root/"codex-image-api/jobs/job/0000/attempt"
        (p/"try-02").mkdir(parents=True)
        (p/"events.jsonl").write_text(events("i1"))
        (p/"try-02/events.jsonl").write_text(events("i2"))
        r = report.Report(int(time.time())-5,int(time.time())+2)
        r.images()
        self.assertEqual(r.result()["total_tokens"],424)


if __name__ == "__main__":
    unittest.main()
