import sys
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, Mock, patch
import speech_worker as worker


class SpeechPriorityTests(unittest.TestCase):
    def test_busy_compute_cannot_displace_editor_but_vram_limits_still_apply(self):
        model = Mock()
        model.transcribe.return_value = ([], SimpleNamespace(language="en"))
        numpy = SimpleNamespace(frombuffer=Mock(),int16=int,float32=float)
        numpy.frombuffer.return_value.astype.return_value = MagicMock()
        modules = {"faster_whisper": SimpleNamespace(WhisperModel=Mock(return_value=model)), "numpy": numpy}
        job = dict(digest="example", lang="en")
        with patch.dict(sys.modules, modules), patch.object(worker,"engine",None), \
             patch.object(worker.subprocess,"check_output",side_effect=[b"5799, 0",b"5800, 100",b"3000, 100",b"2999, 0"]):
            self.assertTrue(worker.infer(job,b"")["busy"])
            self.assertEqual(worker.infer(job,b"")["engine"], "hk-large-v3")
            self.assertEqual(worker.infer(job,b"")["engine"], "hk-large-v3")
            self.assertTrue(worker.infer(job,b"")["busy"])
            self.assertIsNone(worker.engine)
            self.assertEqual(model.transcribe.call_count,2)
