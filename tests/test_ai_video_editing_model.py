import os
from pathlib import Path
import subprocess
import unittest
from unittest.mock import Mock, patch

from features.ai_video_editing import smart_model
from features.ai_video_editing.smart_common import SmartError


class ModelCliTest(unittest.TestCase):
    def invoke(self, result=None, diagnostic=b'', returncode=0, timeout=False):
        def launch(args, **kwargs):
            self.assertEqual(kwargs['env']['CODEX_HOME'], '/private/codex')
            self.assertEqual(args[args.index('-m') + 1], 'configured-model')
            self.assertIn('read-only', args)
            target = Path(args[args.index('-o') + 1])
            kwargs['stderr'].write(diagnostic)
            if result is not None:
                target.write_text(result, encoding='utf8')
            proc = Mock(returncode=returncode, pid=123)
            proc.communicate.return_value = (None, None)
            if timeout:
                proc.communicate.side_effect = [subprocess.TimeoutExpired(args, 30), (None, None)]
            self.proc = proc
            return proc

        with patch.dict(os.environ, {
            'AI_VIDEO_EDITING_VISION_BASE_URL': '',
            'AI_VIDEO_EDITING_CODEX_BIN': 'codex',
            'AI_VIDEO_EDITING_CODEX_HOME': '/private/codex',
            'AI_VIDEO_EDITING_VISION_MODEL': 'configured-model',
        }), patch.object(smart_model.subprocess, 'Popen', side_effect=launch):
            return smart_model.model_json('Translate the supplied subtitle.')

    def test_success_preserves_configured_model_and_json(self):
        self.assertEqual(self.invoke('{"text":"こんにちは"}'), {'text': 'こんにちは'})

    def test_limit_is_visible_without_diagnostic_or_source_leak(self):
        secret = 'private-subtitle-and-secret'
        with self.assertLogs(smart_model.LOG, level='WARNING') as logs:
            with self.assertRaises(SmartError) as caught:
                self.invoke(diagnostic=(secret + '\nERROR: last status: 429 Too Many Requests').encode(), returncode=1)
        self.assertEqual((caught.exception.code, caught.exception.status), ('smart_model_rate_limited', 429))
        self.assertNotIn(secret, str(caught.exception) + str(logs.output))

    def test_unknown_failure_and_missing_output_still_fail(self):
        for code in (0, 1):
            with self.subTest(code=code), self.assertLogs(smart_model.LOG, level='WARNING'):
                with self.assertRaises(SmartError) as caught:
                    self.invoke(diagnostic=b'unknown failure', returncode=code)
                self.assertEqual(caught.exception.code, 'smart_model_unavailable')

    def test_prompt_number_is_not_a_rate_limit(self):
        with self.assertLogs(smart_model.LOG, level='WARNING'), self.assertRaises(SmartError) as caught:
            self.invoke(diagnostic=b'Please translate subtitle 429.\nERROR: connection closed', returncode=1)
        self.assertEqual(caught.exception.code, 'smart_model_unavailable')

    def test_invalid_and_oversized_results_are_not_accepted(self):
        with self.assertRaises(SmartError) as caught:
            self.invoke('not json')
        self.assertEqual(caught.exception.code, 'smart_model_invalid')
        with self.assertLogs(smart_model.LOG, level='WARNING'), self.assertRaises(SmartError) as caught:
            self.invoke('x' * (1024**2 + 1))
        self.assertEqual(caught.exception.code, 'smart_model_unavailable')

    def test_timeout_reaps_only_this_call(self):
        with patch.object(smart_model.os, 'killpg', create=True) as killpg:
            with self.assertRaises(SmartError) as caught:
                self.invoke(timeout=True)
            self.assertEqual(caught.exception.code, 'smart_model_timeout')
            self.assertEqual(self.proc.communicate.call_count, 2)
            if os.name == 'nt':
                self.proc.kill.assert_called_once_with()
            else:
                killpg.assert_called_once_with(123, smart_model.signal.SIGKILL)


if __name__ == '__main__':
    unittest.main()
