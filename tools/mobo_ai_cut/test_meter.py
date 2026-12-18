import json
from pathlib import Path
import sqlite3
from contextlib import closing
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import codex_meter
import mobo_editor


class EditorUsageTest(unittest.TestCase):
    def test_editor_retries_recorded_separately(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ledger = root/"local.sqlite"
            codex_meter.initialize(ledger)
            calls = []
            def fake(cmd, **kwargs):
                index = len(calls)
                calls.append(index)
                data = [{"type":"thread.started","thread_id":"id"+str(index)},
                        {"type":"turn.completed","usage":{"input_tokens":10+index,"output_tokens":5}}]
                Path(cmd[cmd.index("-o")+1]).write_text('{"ok":true}')
                return subprocess.CompletedProcess(cmd,int(index==0),
                    stdout="\n".join(map(json.dumps,data)).encode(),stderr=b"rate limit")
            with patch.object(mobo_editor,"WORK",root), patch.object(mobo_editor.time,"sleep"), \
                 patch.dict(codex_meter.LEDGERS,{"mobo":ledger}), patch.object(subprocess,"run",side_effect=fake):
                got=mobo_editor.call("fixture",stage="cut")
                self.assertTrue(got["ok"])
            with closing(sqlite3.connect(ledger)) as db:
                self.assertEqual(db.execute("select stage,outcome,total_tokens from usage_event order by rowid").fetchall(),
                                 [("cut","error",15),("cut","ok",16)])
            self.assertEqual(len(list(root.glob("receipts/*/*.json"))),1)


if __name__=="__main__":
    unittest.main()
