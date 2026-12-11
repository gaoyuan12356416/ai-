"""Exercise the template IDs through the editor's API and the native prepare transport."""
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from features.tt_auto_posts.publisher import AutoPostExecutionError, AutoPostExecutor, VideoTemplateRoute
from features.tt_auto_posts.tutorial_outro import SOURCE_LIMITS
from features.tt_posts.service import GPUClient
from features.tt_promotion.publishing import config_for


class TutorialOutroTests(unittest.TestCase):
    def test_template_cut_and_channel_budget(self):
        gpu = Mock(spec=GPUClient)
        route = VideoTemplateRoute(gpu, "tt-post-direct-outro-hevc-720x1280-v2", 4.333333)
        executor = AutoPostExecutor.__new__(AutoPostExecutor)
        executor.store = Mock()
        executor.video_template_routes = {"direct_outro": route}
        task = SimpleNamespace(template_id=17, template_version=3)
        self.assertEqual(SOURCE_LIMITS["tutorial_outro_600s"], 580)
        for key, limit in SOURCE_LIMITS.items():
            with self.subTest(template=key):
                _, config = config_for(
                    {"name": key, "account_ids": ["12"], "schedule": {"mode": "fixed", "times": ["01:00"]},
                     "video_template": key}, {"12"}, {}, creator="test",
                )
                self.assertEqual(config["video_template"], key)
                executor.store.get_template.return_value = SimpleNamespace(config=config)
                selected = executor._video_route_for_task(task)
                executor.store.get_template.assert_called_with(17, version=3)
                self.assertIs(selected.gpu_client, gpu)
                self.assertEqual((selected.source_trim_tail_seconds, selected.source_max_seconds), (0, limit))
                if key == "tutorial_outro_600s":
                    self.assertEqual(selected.output_max_seconds, 600)
                    selected.check_output_duration(600)
                    with self.assertRaises(AutoPostExecutionError):
                        selected.check_output_duration(600.001)
                else:
                    self.assertIsNone(selected.output_max_seconds)
                self.assertEqual(selected.source_selection_maximum(1800, limit + 11), 1800)
                self.assertEqual(selected.source_selection_maximum(1800, limit), limit - 11)
        executor.store.get_template.return_value = SimpleNamespace(config={"video_template": "direct_outro"})
        self.assertIs(executor._video_route_for_task(task), route)
        self.assertEqual(route.source_selection_maximum(1800, 600), 600)

    def test_prepare_transport(self):
        gpu = SimpleNamespace(_post=Mock(return_value={}))
        args = dict(job_id="test-tutorial-request", material={"content_id": "abcd", "media_url": "https://example.org/sample.mp4"},
                    source_trim_tail_seconds=0, expected_profile="fixed")
        for cap in (180, 580):
            options = {"output_max_seconds": 600} if cap == 580 else {}
            GPUClient.prepare(gpu, **args, source_max_seconds=cap, **options)
            path, body = gpu._post.call_args[0]
            self.assertEqual(path, "/internal/tt-post/prepare")
            self.assertEqual(body["source_max_seconds"], cap)
            self.assertEqual(body.get("output_max_seconds"), options.get("output_max_seconds"))
        GPUClient.prepare(gpu, **args)
        self.assertNotIn("source_max_seconds", gpu._post.call_args[0][1])

