import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import mobo_editor as ed


class PrefixRollout(unittest.TestCase):
    def test_limit_to_eligible_turns_and_reject_stale_worker(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(ed, "HERE", Path(tmp)):
            with patch.object(Path, "resolve", return_value=Path(tmp)):
                for stage in ("selection", "review", "seams", "recap", "cut", "refine"):
                    self.assertEqual(ed.compact_prefix(stage, "00000000"), stage in ("cut", "refine"))
                self.assertEqual(sum(ed.compact_prefix("refine", f"{k:08x}") for k in range(1000)), 50)
            with patch.object(Path, "resolve", return_value=Path(tmp) / "old"):
                self.assertFalse(ed.compact_prefix("cut", "00000000"))
            with patch.object(Path, "resolve", side_effect=OSError):
                self.assertFalse(ed.compact_prefix("cut", "00000000"))

    def test_exact_same_model_prompt_ordered_images_and_receipt(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            files = [base / name for name in ("z.png", "a.png")]
            for image in files:
                image.write_bytes(b"fixture bytes")
            attempts = []
            def fake(args, **opts):
                args = list(args)
                dest = Path(args[args.index("-o")+1])
                dest.write_text('{"ok":true}', encoding="utf8")
                args[args.index("-o")+1] = "RESULT"
                attempts.append((args, opts))
                return subprocess.CompletedProcess(args, 0, stdout=b'{"type":"turn.completed"}', stderr=b"")
            with patch.object(ed, "ROOT", base), patch.object(ed, "WORK", base / "editor"), \
                 patch.object(ed, "record_usage") as meter, patch.object(ed.subprocess, "run", side_effect=fake):
                for stage in ("cut", "refine"):
                    for state in (False, True):
                        with patch.object(ed, "compact_prefix", return_value=state):
                            self.assertEqual(ed.call("test", images=files, stage=stage), {"ok": True})
                    (a, x), (b, y) = attempts[-2:]
                    index = b.index("features.apps=false")
                    self.assertEqual(b[index-1], "-c")
                    self.assertEqual(a, b[:index-1]+b[index+1:])
                    self.assertEqual(x, y)
                    self.assertEqual(y["input"], (ed.identity()+"\n工作环节 "+stage+"\ntest").encode())
                    self.assertEqual([b[i+1] for i, item in enumerate(b) if item == "-i"], list(map(str, files)))
                    for item in ('model_reasoning_effort="max"', "gpt-6.3-astra", "--ephemeral", "read-only"):
                        self.assertIn(item, b)
                self.assertEqual(meter.call_count, 4)
                receipts = [json.loads(p.read_bytes()) for p in base.glob("editor/receipts/*/*.json")]
                self.assertEqual(len(receipts), 4)
                self.assertEqual({r["input_profile"] for r in receipts}, {"editor-default-v1","editor-no-apps-v1"})


if __name__ == "__main__":
    unittest.main()
