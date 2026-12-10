import unittest

from features.tt_posts.core import render_caption_template
from features.tt_promotion.pub_copy import caption_parts, caption_similarity, render_ai_caption


class TikTokCaptionTest(unittest.TestCase):
    def setUp(self):
        self.row = dict(id="slot-1", language="zh-tw", profile="打開我的主頁連結。", search="輸入上方的代碼。",
                        opening="醫師救回了病人。", turn="家人卻不相信是她救的。", tags=["天才醫師", "隱藏身分"])

    def render(self, **changes):
        return render_ai_caption(dict(self.row, **changes), "slot-1", "zh-tw", r"[\u3400-\u9fff]")

    def test_frozen_code_and_local_tags_in_final_caption(self):
        draft = self.render()
        published = render_caption_template(draft, "series123", code="A7K2")
        self.assertEqual(published, '🔍 【A7K2】\n👉 打開我的主頁連結。\n輸入上方的代碼。\n'
                         '醫師救回了病人。\n家人卻不相信是她救的。\n#天才醫師 #隱藏身分')
        self.assertEqual(draft.count("{code}"), 1)
        self.assertEqual(self.render(tags="天才醫師 隱藏身分"), draft)

    def test_invalid_draft_never_reaches_macro_expansion(self):
        for changes in [dict(search="搜尋 {code}"), dict(search="搜尋 {code} {code}"),
                        dict(turn="看這裡 {url}"), dict(opening="秘密是 {code}"),
                        dict(profile="Open my bio!"), dict(tags=["Romance", "#romance"]),
                        dict(tags=["戀愛", "#好 好"]), dict(language="en"), dict(id="other-slot")]:
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.render(**changes)

    def test_mention_in_ai_copy_is_generated_only_as_the_requested_placeholder(self):
        row = dict(self.row, hook=self.row["opening"] + self.row["turn"], cta="點開 {main_account} 主頁連結並輸入代碼")
        caption = render_ai_caption(row, "slot-1", "zh-tw", mention=True)
        from features.tt_promotion.main_mention import expand
        final = render_caption_template(expand(caption, {"username": "drama.en"}), "series123", code="A7K2")
        self.assertIn("@drama.en", final)
        self.assertTrue(final.startswith("🔍 【A7K2】\n👉 "))
        self.assertNotIn("{", final)
        for profile in ("更多短劇請看 @guessed", "{main_account} {main_account}"):
            with self.assertRaisesRegex(ValueError, "tt_caption_profile_mention"):
                render_ai_caption(dict(row, cta=profile), "slot-1", "zh-tw", mention=True)

    def test_general_history_recognizes_repeat_of_only_the_search_line(self):
        history = [caption_parts(self.render())]
        changed = self.render(profile="點開簡介。", opening="男孩認出了陌生人。", turn="他的朋友卻毫不知情。")
        self.assertGreaterEqual(caption_similarity(changed, history), 0.70)
        unique = changed.replace("輸入上方的代碼。", "用短碼尋找這部劇。")
        self.assertLess(caption_similarity(unique, history), 0.70)
        self.assertGreaterEqual(caption_similarity(unique.replace("點開簡介。", self.row["profile"]), history), 0.70)

    def test_generation_limit_counts_utf16_including_formatting(self):
        # A supplementary-plane ideograph consumes two UTF-16 units but one Python character.
        opening = self.row['opening']
        available = 2000 - len(self.render().encode('utf-16-le')) // 2
        opening += '𠮷' * (available // 2) + '字' * (available % 2)
        self.assertEqual(len(self.render(opening=opening).encode('utf-16-le')) // 2, 2000)
        with self.assertRaisesRegex(ValueError, 'generated_caption_too_long'):
            self.render(opening=opening + '字')
