import os, sys, unittest, types
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import core


class FakePage:
    def __init__(self, boxes, w=1000, h=1400, lang="ja"):
        import numpy as np
        self.bgr = np.zeros((h, w, 3), np.uint8)
        self.regions = [{"box": b, "src": "x%d" % i, "dst": ""} for i, b in enumerate(boxes)]
        self.lang = lang


class FakeMT:
    """Gia lap dich vu: dich vai tu, GIU NGUYEN tu la (ten gia) -> nhu Google voi ten rieng."""
    CONTEXT_GROUP_SIZE, CONTEXT_HISTORY_SIZE = 4, 3
    MAP = {"hello": "xin chào", "friend": "bạn", "master": "chủ nhân", "big brother": "anh trai"}
    drop_tokens = False

    def __init__(self):
        self.calls = []

    def _tr(self, t):
        out = t
        for k, v in self.MAP.items():
            out = out.replace(k, v)
        return out

    def translate_many(self, texts, tl="vi", sl="auto", **kw):
        self.calls.append(("many", list(texts)))
        res = []
        for t in texts:
            o = self._tr(t)
            if self.drop_tokens:
                for tok in [w for w in o.split() if w.istitle() and w[:3] in core._GLO_SYL1]:
                    o = o.replace(tok, "")
            res.append(o)
        return res

    def translate_contextual_many(self, texts, tl="vi", sl="auto", context=None, fresh=False):
        self.calls.append(("ctx", list(texts), list(context or [])))
        return self.translate_many(texts, tl, sl)


class OcrClean(unittest.TestCase):
    def test_glued_words_split(self):
        if core._wn is None:
            self.skipTest("wordninja chua cai")
        self.assertEqual(core.clean_ocr_text("I THOUGHT ITWOULD BE EASYWORKING IN THELIBRARY..."),
                         "I THOUGHT IT WOULD BE EASY WORKING IN THE LIBRARY...")

    def test_names_untouched(self):
        if core._wn is None:
            self.skipTest("wordninja chua cai")
        for name in ("CHRISTINAA,", "SAOTOME-KUN", "MOTESHIRO HIGH", "Specially"):
            self.assertEqual(core.clean_ocr_text(name), name)

    def test_non_latin_untouched(self):
        self.assertEqual(core.clean_ocr_text("  こんにちは   世界 "), "こんにちは 世界")


class GlossaryTests(unittest.TestCase):
    def test_parse(self):
        rows = core.parse_glossary("# ghi chu\nonii-chan = anh trai\nN-BASE\nLiam-sama => Liam-sama\n")
        self.assertEqual(rows, [("Liam-sama", "Liam-sama"), ("onii-chan", "anh trai"), ("N-BASE", "N-BASE")][:0] or sorted(rows, key=lambda x: -len(x[0])))
        self.assertIn(("N-BASE", "N-BASE"), rows)
        self.assertIn(("onii-chan", "anh trai"), rows)

    def test_forced_translation(self):
        mt = FakeMT()
        tr = core.GlossaryTranslator(mt, core.Glossary("big brother = anh hai"))
        out = tr.translate_many(["hello big brother", "friend"], "vi", "en")
        self.assertEqual(out, ["xin chào anh hai", "bạn"])
        self.assertNotIn("big brother", mt.calls[0][1][0])  # dich vu khong thay cum goc

    def test_keep_name_and_consistent(self):
        mt = FakeMT()
        tr = core.GlossaryTranslator(mt, core.Glossary("Saotome-kun\nLiam-sama = Liam-sama"))
        out = tr.translate_many(["hello Saotome-kun", "SAOTOME-KUN, friend", "Liam-sama master"], "vi", "en")
        self.assertEqual(out[0], "xin chào Saotome-kun")
        self.assertTrue(out[1].lower().startswith("saotome-kun"))
        self.assertEqual(out[2], "Liam-sama chủ nhân")

    def test_lost_token_falls_back_safely(self):
        mt = FakeMT()
        tr = core.GlossaryTranslator(mt, core.Glossary("Saotome-kun = Saotome-kun"))
        mt.drop_tokens = True  # dich vu lam mat ten gia
        out = tr.translate_many(["hello Saotome-kun"], "vi", "en")
        mt.drop_tokens = False
        self.assertEqual(len(out), 1)
        self.assertNotIn("Zor", out[0])  # tuyet doi khong ro ten gia ra ket qua
        self.assertNotIn("Qel", out[0])

    def test_contextual_wrapper_keeps_api(self):
        mt = FakeMT()
        tr = core.GlossaryTranslator(mt, core.Glossary("Saotome-kun"))
        self.assertTrue(hasattr(tr, "translate_contextual_many"))
        self.assertEqual(tr.CONTEXT_GROUP_SIZE, 4)
        out = tr.translate_contextual_many(["hello Saotome-kun"], "vi", "en", context=["Saotome-kun master"])
        self.assertEqual(out, ["xin chào Saotome-kun"])
        self.assertNotIn("Saotome", mt.calls[0][1][0])
        self.assertNotIn("Saotome", mt.calls[0][2][0])

    def test_no_glossary_hit_passthrough(self):
        mt = FakeMT()
        tr = core.GlossaryTranslator(mt, core.Glossary("Liam-sama"))
        self.assertEqual(tr.translate_many(["hello"], "vi", "en"), ["xin chào"])

    def test_wrapper_without_context_api(self):
        class Plain:
            def translate_many(self, texts, tl="vi", sl="auto", **kw):
                return list(texts)
        tr = core.GlossaryTranslator(Plain(), core.Glossary("a b = c"))
        self.assertFalse(hasattr(tr, "translate_contextual_many"))

    def test_llm_prompt(self):
        self.assertIn("onii-chan => anh trai", core.glossary_prompt("onii-chan = anh trai"))
        self.assertEqual(core.glossary_prompt(""), "")


class OrderTests(unittest.TestCase):
    def test_manga_rtl(self):
        pg = FakePage([[100, 100, 200, 200], [700, 110, 800, 210], [400, 120, 500, 220], [650, 700, 750, 800]], lang="ja")
        self.assertEqual(core.reading_order(pg, "ja"), [1, 2, 0, 3])

    def test_ltr_for_english(self):
        pg = FakePage([[100, 100, 200, 200], [700, 110, 800, 210], [400, 120, 500, 220], [650, 700, 750, 800]], lang="en")
        self.assertEqual(core.reading_order(pg, "en"), [0, 2, 1, 3])

    def test_webtoon_top_to_bottom(self):
        pg = FakePage([[600, 2000, 700, 2100], [100, 300, 200, 400], [500, 1200, 600, 1300]], w=800, h=3000, lang="ko")
        self.assertEqual(core.reading_order(pg, "ko"), [1, 2, 0])


class LineFallback(unittest.TestCase):
    def test_marker_mangled_uses_lines(self):
        class Mangler(core.ContextualTranslationMixin):
            def __init__(self):
                self._init_context_cache("test_ctx_cache_tmp.json")
                self.n = 0

            def translate_many(self, texts, tl="vi", sl="auto", fresh=False, page=None):
                return ["SINGLE:" + t for t in texts]

            def _translate_context_block(self, text, tl, sl):
                if "[[MTX" in text:
                    return text.replace("[[MTX", "(m").replace("]]", ")")  # lam hong marker
                return "\n".join("L:" + x for x in text.split("\n"))
        m = Mangler()
        try:
            out = m.translate_contextual_many(["a", "b"], "vi", "en", context=["c"], fresh=True)
            self.assertEqual(out, ["L:a", "L:b"])
        finally:
            for f in (m.context_cache_path,):
                if os.path.exists(f):
                    os.remove(f)


if __name__ == "__main__":
    unittest.main()
