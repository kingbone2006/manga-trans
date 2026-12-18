import os
import re
import tempfile
import threading
import unittest
from types import SimpleNamespace

import core


class FakeContextTranslator(core.ContextualTranslationMixin):
    def __init__(self, cache_path, strip_markers=False):
        self.calls = []
        self.fallback_calls = []
        self.strip_markers = strip_markers
        self.context_cache = {}
        self.context_cache_path = cache_path
        self.context_cache_lock = threading.Lock()

    def _translate_context_block(self, text, target, source):
        self.calls.append(text)
        rows = []
        for line in text.splitlines():
            match = re.match(r"(\[\[MTX\d{4}\]\])\s*(.*)", line)
            if match:
                marker, value = match.groups()
                rows.append((marker if not self.strip_markers else "", "VI:" + value))
        return "\n".join((marker + " " if marker else "") + value for marker, value in rows)

    def translate_many(self, texts, target="vi", source="auto", fresh=False):
        self.fallback_calls.append(list(texts))
        return ["FB:" + value for value in texts]


class ContextTranslationTests(unittest.TestCase):
    def test_marker_parser_preserves_region_mapping(self):
        translated = (
            "[[MTX0002]] Câu thứ ba!\n"
            "[[MTX0000]] Câu thứ nhất?\n"
            "[[MTX0001]] Câu thứ hai."
        )
        self.assertEqual(
            core.ContextualTranslationMixin._parse_context_block(translated, 3),
            ["Câu thứ nhất?", "Câu thứ hai.", "Câu thứ ba!"],
        )

    def test_context_is_sent_as_one_block_and_cached_separately(self):
        with tempfile.TemporaryDirectory() as folder:
            translator = FakeContextTranslator(os.path.join(folder, "context.json"))
            source = ["Where have you been?", "I was looking for you."]
            context = ["I waited all night."]
            expected = ["VI:Where have you been?", "VI:I was looking for you."]

            self.assertEqual(translator.translate_contextual_many(source, context=context), expected)
            self.assertEqual(len(translator.calls), 1)
            self.assertIn("I waited all night.", translator.calls[0])
            self.assertEqual(translator.translate_contextual_many(source, context=context), expected)
            self.assertEqual(len(translator.calls), 1, "same context should hit the contextual cache")

            translator.translate_contextual_many(source, context=["A different previous line."])
            self.assertEqual(len(translator.calls), 2, "different context must use a different cache key")

    def test_marker_failure_falls_back_without_misaligning_regions(self):
        with tempfile.TemporaryDirectory() as folder:
            translator = FakeContextTranslator(os.path.join(folder, "context.json"), strip_markers=True)
            result = translator.translate_contextual_many(["First line", "Second line"], context=["Previous"])
            self.assertEqual(result, ["FB:First line", "FB:Second line"])
            self.assertEqual(translator.fallback_calls, [["First line", "Second line"]])

    def test_long_group_is_split_and_rolling_history_is_kept(self):
        with tempfile.TemporaryDirectory() as folder:
            translator = FakeContextTranslator(os.path.join(folder, "context.json"))
            lines = ["Line %d" % i for i in range(1, 6)]
            result = translator.translate_contextual_many(lines)
            self.assertEqual(result, ["VI:" + line for line in lines])
            self.assertEqual(len(translator.calls), 2)
            self.assertIn("Line 3", translator.calls[1])
            self.assertIn("Line 4", translator.calls[1])
            self.assertIn("Line 5", translator.calls[1])

    def test_google_and_microsoft_send_one_combined_text_item(self):
        with tempfile.TemporaryDirectory() as folder:
            google = core.GTranslate.__new__(core.GTranslate)
            google.last = 0.0
            google.browser_api_enabled = True
            google.browser_api_cool_until = 0.0
            google.browser_api_failures = 0
            google.notify = lambda _message: None
            google._throttle = lambda: None
            google_payloads = []

            def fake_google_batch(texts, target, source):
                google_payloads.append(list(texts))
                return [texts[0].replace("Hello", "Xin chào").replace("How are you", "Bạn khỏe không")]

            google._browser_batch = fake_google_batch
            google._init_context_cache(os.path.join(folder, "google.json"))
            google_result = google.translate_contextual_many(["Hello", "How are you"], context=["Previous line"])
            self.assertEqual(google_payloads and len(google_payloads[0]), 1)
            self.assertIn("Hello", google_payloads[0][0])
            self.assertIn("How are you", google_payloads[0][0])
            self.assertEqual(google_result, ["Xin chào", "Bạn khỏe không"])

            microsoft = core.MicrosoftEdgeTranslate.__new__(core.MicrosoftEdgeTranslate)
            microsoft.last = 0.0
            microsoft._throttle = lambda: None
            microsoft_payloads = []

            def fake_microsoft_batch(texts, target, source):
                microsoft_payloads.append(list(texts))
                return [texts[0].replace("Hello", "Xin chào").replace("How are you", "Bạn khỏe không")]

            microsoft._translate_batch = fake_microsoft_batch
            microsoft._init_context_cache(os.path.join(folder, "microsoft.json"))
            microsoft_result = microsoft.translate_contextual_many(["Hello", "How are you"], context=["Previous line"])
            self.assertEqual(len(microsoft_payloads[0]), 1)
            self.assertIn("Hello", microsoft_payloads[0][0])
            self.assertIn("How are you", microsoft_payloads[0][0])
            self.assertEqual(microsoft_result, ["Xin chào", "Bạn khỏe không"])

    def test_chapter_context_key_does_not_cross_directories(self):
        first = SimpleNamespace(root="Manga", rel="Chapter 01/001.png", name="001.png")
        next_page = SimpleNamespace(root="Manga", rel="Chapter 01/002.png", name="002.png")
        other_chapter = SimpleNamespace(root="Manga", rel="Chapter 02/001.png", name="001.png")
        self.assertEqual(core._translation_context_key(first), core._translation_context_key(next_page))
        self.assertNotEqual(core._translation_context_key(first), core._translation_context_key(other_chapter))

    def test_online_pipeline_carries_context_between_pages_and_resets_per_chapter(self):
        class Engines:
            def __init__(self, translator):
                self._translator = translator

            def translator(self, cfg):
                return self._translator

        def make_page(name, rel, lines):
            return SimpleNamespace(
                name=name,
                root="Manga",
                rel=rel,
                lang=None,
                regions=[{"src": line, "dst": ""} for line in lines],
            )

        with tempfile.TemporaryDirectory() as folder:
            translator = FakeContextTranslator(os.path.join(folder, "context.json"))
            page1 = make_page("001.png", "Chapter 01/001.png", ["P1 line %d" % i for i in range(1, 6)])
            page2 = make_page("002.png", "Chapter 01/002.png", ["P2 line 1", "P2 line 2"])
            page3 = make_page("001.png", "Chapter 02/001.png", ["Other chapter 1", "Other chapter 2"])

            errors = core.run_pipeline(
                [page1, page2, page3],
                {"target": "vi", "source": "auto", "tr": {"engine": "edge"}},
                Engines(translator), False, lambda _message: None, False,
                lambda _done, _total: None, lambda: False, {"translate"},
            )
            self.assertEqual(errors, [])
            self.assertTrue(all(region["dst"].startswith("VI:")
                                for page in (page1, page2, page3) for region in page.regions))

            page2_request = next(call for call in translator.calls if "P2 line 1" in call)
            self.assertTrue(all(line in page2_request for line in ("P1 line 3", "P1 line 4", "P1 line 5")))
            chapter2_request = next(call for call in translator.calls if "Other chapter 1" in call)
            self.assertNotIn("P1 line", chapter2_request)
            self.assertNotIn("P2 line", chapter2_request)


if __name__ == "__main__":
    unittest.main()
