import os
from pathlib import Path
import subprocess
import tempfile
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
            'AI_VIDEO_EDITING_FALLBACK_MODEL': '',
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


class ModelFallbackTest(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, {
            'AI_VIDEO_EDITING_VISION_BASE_URL': '',
            'AI_VIDEO_EDITING_CODEX_BIN': 'codex',
            'AI_VIDEO_EDITING_CODEX_HOME': '/private/codex',
            'AI_VIDEO_EDITING_VISION_MODEL': 'primary-model',
            'AI_VIDEO_EDITING_FALLBACK_MODEL': 'backup-model',
        })
        env.start()
        self.addCleanup(env.stop)

    def test_cli_429_switches_once_and_keeps_prompt_images_and_credentials(self):
        calls = []
        with tempfile.TemporaryDirectory() as folder:
            picture = Path(folder)/'frame.png'
            picture.write_bytes(b'fixture')

            def launch(args, **kwargs):
                target = Path(args[args.index('-o') + 1])
                model = args[args.index('-m') + 1]
                self.assertEqual(kwargs['env']['CODEX_HOME'], '/private/codex')
                self.assertEqual(args[args.index('-i') + 1], str(picture.resolve()))
                self.assertEqual(target.parent.parent, Path(folder).resolve())
                proc = Mock(returncode=1 if not calls else 0)
                proc.communicate.return_value = (None, None)
                if not calls:
                    # An unsuccessful call may leave output. It must not leak
                    # into the next model's fresh working directory.
                    target.write_text('{"text":"stale"}')
                    kwargs['stderr'].write(b'ERROR: exceeded retry limit, last status: 429 Too Many Requests')
                else:
                    self.assertEqual(model, 'backup-model')
                    self.assertNotEqual(target, calls[0][1])
                    self.assertFalse(calls[0][1].exists())
                    target.write_text('{"text":"こんにちは"}', encoding='utf8')
                calls.append((model, target, proc))
                return proc

            with patch.object(smart_model.subprocess, 'Popen', side_effect=launch), \
                    self.assertLogs(smart_model.LOG, level='INFO') as logs:
                result = smart_model.model_json('same prompt', [picture], workdir=folder)
        self.assertEqual(result, {'text': 'こんにちは'})
        self.assertEqual([x[0] for x in calls], ['primary-model', 'backup-model'])
        self.assertEqual(calls[0][2].communicate.call_args, calls[1][2].communicate.call_args)
        self.assertEqual(os.environ['AI_VIDEO_EDITING_VISION_MODEL'], 'primary-model')
        self.assertTrue(any('fallback succeeded' in x for x in logs.output))

    def test_second_failure_is_reported_without_a_third_attempt(self):
        for code, status, message in [('smart_model_rate_limited', 429, '仍然限流'),
                                      ('smart_model_timeout', 503, '模型调用超时'),
                                      ('smart_model_invalid', 502, '模型返回了无效的 JSON')]:
            with self.subTest(code=code), patch.object(smart_model, '_model_json_once', side_effect=[
                SmartError('smart_model_rate_limited', '限流', 429), SmartError(code, message, status),
            ]) as call, self.assertLogs(smart_model.LOG, level='WARNING'):
                with self.assertRaises(SmartError) as caught:
                    smart_model.model_json('input')
                self.assertEqual(call.call_count, 2)
                self.assertEqual((caught.exception.code, caught.exception.status), (code, status))
                self.assertIn('已切换备用模型重试一次', caught.exception.message)
                self.assertIn(message, caught.exception.message)

    def test_non_429_does_not_switch_models(self):
        for code in ('smart_model_timeout', 'smart_model_invalid', 'smart_model_unavailable'):
            error = SmartError(code, 'original failure', 503)
            with self.subTest(code=code), patch.object(smart_model, '_model_json_once', side_effect=error) as call:
                with self.assertRaises(SmartError) as caught:
                    smart_model.model_json('input')
                self.assertIs(caught.exception, error)
                self.assertEqual(call.call_count, 1)

    def test_empty_or_identical_fallback_does_not_retry_same_model(self):
        for backup in ('', 'primary-model'):
            with self.subTest(backup=backup), patch.dict(os.environ, {'AI_VIDEO_EDITING_FALLBACK_MODEL': backup}), \
                    patch.object(smart_model, '_model_json_once', side_effect=SmartError('smart_model_rate_limited', '限流', 429)) as call:
                with self.assertRaises(SmartError):
                    smart_model.model_json('input')
                self.assertEqual(call.call_count, 1)

    def test_success_does_not_use_fallback(self):
        with patch.object(smart_model, '_model_json_once', return_value={'ok': True}) as call:
            self.assertEqual(smart_model.model_json('input'), {'ok': True})
        self.assertEqual(call.call_count, 1)

    def test_gateway_429_switches_model_with_same_payload_and_auth(self):
        limited = Mock(status_code=429)
        success = Mock(status_code=200)
        success.json.return_value = {'choices': [{'message': {'content': '{"ok":true}'}}]}
        with patch.dict(os.environ, {'AI_VIDEO_EDITING_VISION_BASE_URL': 'https://gateway.invalid/v1',
                                     'AI_VIDEO_EDITING_VISION_API_KEY': 'test-only-secret'}), \
                patch('requests.post', side_effect=[limited, success]) as post:
            self.assertEqual(smart_model.model_json('same prompt'), {'ok': True})
        first, second = post.call_args_list
        self.assertEqual(post.call_count, 2)
        self.assertEqual(first.args, second.args)
        self.assertEqual(first.kwargs['headers'], second.kwargs['headers'])
        self.assertEqual(first.kwargs['json']['messages'], second.kwargs['json']['messages'])
        self.assertEqual([first.kwargs['json']['model'], second.kwargs['json']['model']],
                         ['primary-model', 'backup-model'])

    def test_gateway_non_429_does_not_retry(self):
        with patch.dict(os.environ, {'AI_VIDEO_EDITING_VISION_BASE_URL': 'https://gateway.invalid/v1'}), \
                patch('requests.post', return_value=Mock(status_code=503)) as post:
            with self.assertRaises(SmartError) as caught:
                smart_model.model_json('input')
        self.assertEqual(caught.exception.code, 'smart_model_unavailable')
        self.assertEqual(post.call_count, 1)

    def test_gateway_second_429_is_terminal(self):
        with patch.dict(os.environ, {'AI_VIDEO_EDITING_VISION_BASE_URL': 'https://gateway.invalid/v1'}), \
                patch('requests.post', return_value=Mock(status_code=429)) as post, \
                self.assertLogs(smart_model.LOG, level='WARNING'):
            with self.assertRaises(SmartError) as caught:
                smart_model.model_json('input')
        self.assertEqual(caught.exception.code, 'smart_model_rate_limited')
        self.assertIn('已切换备用模型重试一次', caught.exception.message)
        self.assertEqual(post.call_count, 2)


if __name__ == '__main__':
    unittest.main()
