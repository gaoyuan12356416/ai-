"""Exercise the template IDs through the editor's API and the native prepare transport."""
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from features.tt_auto_posts.publisher import AutoPostExecutionError, AutoPostExecutor, VideoTemplateRoute
from features.tt_auto_posts.tutorial_outro import (
    CODE_GUIDE, CODE_GUIDE_180S, CODE_GUIDE_600S, SOURCE_LIMITS, guide_caption_template, guide_fields,
)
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
        self.assertEqual(SOURCE_LIMITS[CODE_GUIDE_180S], 180)
        self.assertEqual(SOURCE_LIMITS[CODE_GUIDE_600S], 580)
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
                self.assertEqual(selected.code_guide, key in (CODE_GUIDE, CODE_GUIDE_180S, CODE_GUIDE_600S))
                cinema = key in (CODE_GUIDE_180S, CODE_GUIDE_600S)
                self.assertEqual(selected.cinema_guide, cinema)
                if selected.code_guide:
                    expected = {"code": "WY23", "handle": "poster.01"}
                    if cinema:
                        expected["style"] = "cinema-v1"
                    self.assertEqual(selected.guide_identity("🔍 【WY23】\nStory", "@poster.01"), expected)
                reserve = 18 if selected.code_guide else 11
                if key in ("tutorial_outro_600s", CODE_GUIDE, CODE_GUIDE_600S):
                    self.assertEqual(selected.output_max_seconds, 600)
                    selected.check_output_duration(600)
                    with self.assertRaises(AutoPostExecutionError):
                        selected.check_output_duration(600.001)
                elif key == CODE_GUIDE_180S:
                    self.assertEqual(selected.output_max_seconds, 198)
                    selected.check_output_duration(197.5)
                    self.assertEqual(selected.source_selection_maximum(1800, 180), 162)
                    with self.assertRaises(AutoPostExecutionError):
                        selected.check_output_duration(198.001)
                else:
                    self.assertIsNone(selected.output_max_seconds)
                self.assertEqual(selected.source_selection_maximum(1800, limit + reserve), 1800)
                self.assertEqual(selected.source_selection_maximum(1800, limit), limit - reserve)
        executor.store.get_template.return_value = SimpleNamespace(config={"video_template": "direct_outro"})
        self.assertIs(executor._video_route_for_task(task), route)
        self.assertEqual(route.source_selection_maximum(1800, 600), 600)

    def test_guide_caption(self):
        self.assertEqual(guide_caption_template("{desc} {code}"), "🔍 【{code}】\n{desc}")
        self.assertEqual(guide_caption_template("Type {code}"), "🔍 【{code}】\nType {code}")
        for original in ("Story", "🔍 【{code}】\nStory", "Story\n{code}", "【{code}】\nStory"):
            template = guide_caption_template(original)
            self.assertEqual(template, "🔍 【{code}】\nStory")
            for code in ("K7P2", "09AZ"):
                self.assertEqual(guide_fields(template.format(code=code), "@demo.1"),
                                 {"code": code, "handle": "demo.1"})
        with self.assertRaises(ValueError):
            guide_fields("Story\n🔍 【A123】", "")
        self.assertEqual(guide_fields("🔍 【Z222】", "Display Name")["handle"], "")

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
        self.assertNotIn("code_guide", gpu._post.call_args[0][1])
        guide = {"code": "K7P2", "handle": "demo.1"}
        for cut, cap in [(180, 198), (580, 600)]:
            GPUClient.prepare(gpu, **args, source_max_seconds=cut, output_max_seconds=cap, code_guide=guide)
            sent = gpu._post.call_args[0][1]
            self.assertEqual(sent["code_guide"], guide)
            self.assertEqual((sent["source_max_seconds"], sent["output_max_seconds"]), (cut, cap))

