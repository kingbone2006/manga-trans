# -*- coding: utf-8 -*-
"""MangaTrans core: detect -> OCR (chon model) -> dich (chon model, local hoac online) -> xoa chu -> chen chu."""
import os, sys, io, re, math, html, unicodedata, json, time, base64, random, socket, shutil, atexit, zipfile, subprocess, threading, urllib.parse, urllib.request, urllib.error, hashlib
import numpy as np
import cv2
from PIL import Image, ImageDraw, ImageFont

HERE = os.path.dirname(os.path.abspath(__file__))
TARGETS = {"vi": "Tiếng Việt", "en": "English", "es": "Español", "fr": "Français", "id": "Bahasa Indonesia", "pt": "Português"}
LANGNAME = {"vi": "Vietnamese", "en": "English", "es": "Spanish", "fr": "French", "id": "Indonesian", "pt": "Portuguese"}
DEFAULT_COMIC = "Mali-Bold.ttf"
FONT_NAMES = ["segoeuib.ttf", "arialbd.ttf", "tahomabd.ttf", "verdanab.ttf", "seguisb.ttf", "calibrib.ttf", "segoeui.ttf",
              "arial.ttf", "tahoma.ttf", "verdana.ttf", "calibri.ttf", "timesbd.ttf", "times.ttf", "comic.ttf",
              "DejaVuSans-Bold.ttf", "DejaVuSans.ttf", "LiberationSans-Bold.ttf", "LiberationSans-Regular.ttf", "Arial.ttf"]
FONT_DIRS = [os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts"), "/usr/share/fonts/truetype/dejavu",
             "/usr/share/fonts/truetype/liberation", "/System/Library/Fonts/Supplemental", "/Library/Fonts"]
DETECTORS = [("ogkalu/comic-text-segmenter-yolov8m", "comic-text-segmenter.pt"),
             ("ogkalu/comic-speech-bubble-detector-yolov8m", "comic-speech-bubble-detector.pt")]
NLLB = {"ja": "jpn_Jpan", "ko": "kor_Hang", "zh": "zho_Hans", "en": "eng_Latn", "vi": "vie_Latn", "es": "spa_Latn",
        "fr": "fra_Latn", "id": "ind_Latn", "pt": "por_Latn"}

DEFAULTS = {
    "target": "vi", "source": "auto", "detector": "", "font": "", "detect_mode": "both", "device": "auto",
    "gguf": {"exe": "", "ngl": 99, "ctx": 4096, "backend": "vulkan"},
    "ocr": {"engine": "auto", "manga_model": "", "endpoint": "http://127.0.0.1:11434/v1", "model": "", "key": "",
            "gguf_path": "", "gguf_mmproj": "", "gguf_preset": "", "prompt": ""},
    "typeset": {"caps": True, "fit": True, "scale": 100},
    "inpaint": {"engine": "auto", "model": "", "mask": "ai", "seg_model": "", "grow": 3},
    "tr": {"engine": "google", "endpoint": "http://127.0.0.1:11434/v1", "model": "", "key": "",
           "hf_model": "facebook/nllb-200-distilled-600M", "gguf_path": "", "gguf_mmproj": "", "gcloud_key": "",
           "vision": False, "reasoning": "default", "instructions": "", "glossary": ""},
}


def load_settings():
    cfg = json.loads(json.dumps(DEFAULTS))
    try:
        d = json.load(open(os.path.join(HERE, "settings.json"), encoding="utf-8"))
        for k, v in d.items():
            if isinstance(v, dict) and isinstance(cfg.get(k), dict):
                cfg[k].update(v)
            else:
                cfg[k] = v
    except Exception:  # noqa
        pass
    # Chi duy tri hai che do cong khai. Cac gia tri cu (yolo/craft) duoc dua ve YOLO + CRAFT.
    cfg["detect_mode"] = "rfdetr" if cfg.get("detect_mode") == "rfdetr" else "both"
    return cfg


def save_settings(cfg):
    json.dump(cfg, open(os.path.join(HERE, "settings.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=2)


def script_counts(s):
    kana = sum("\u3040" <= c <= "\u30ff" for c in s)
    hang = sum("\uac00" <= c <= "\ud7af" or "\u1100" <= c <= "\u11ff" for c in s)
    han = sum("\u4e00" <= c <= "\u9fff" for c in s)
    return kana, hang, han


def lang_of_text(t):
    k, h, c = script_counts(t)
    return "ja" if k else "ko" if h else "zh" if c else "en"


def bundled_fonts():
    d = os.path.join(HERE, "fonts")
    if not os.path.isdir(d):
        return []
    fs = [f for f in sorted(os.listdir(d)) if f.lower().endswith((".ttf", ".otf"))]
    fs.sort(key=lambda f: (f.lower() != DEFAULT_COMIC.lower(),))  # font truyen tranh mac dinh dung dau
    return [os.path.join(d, f) for f in fs]


def font_candidates(pref=""):
    """Danh sach font theo thu tu uu tien: font nguoi dung chon, thu muc fonts/, roi font he thong."""
    out = [pref] if pref else []
    out += bundled_fonts()
    for n in FONT_NAMES:
        for d in FONT_DIRS:
            out.append(os.path.join(d, n))
    seen, res = set(), []
    for p in out:
        if p and p not in seen and os.path.exists(p):
            seen.add(p)
            res.append(p)
    return res


def find_font(cfg):
    f = (cfg.get("font") or "").strip()
    if f and os.path.exists(f):
        return f
    c = font_candidates()
    return c[0] if c else None


_GLYPH = {}
_FONTOBJ = {}


def has_glyph(path, ch):
    """Font co ve duoc ky tu nay khong (so sanh voi o vuong 'tofu' khi thieu glyph)."""
    key = (path, ch)
    if key in _GLYPH:
        return _GLYPH[key]
    try:
        font = _FONTOBJ.get(path)
        if font is None:
            font = _FONTOBJ[path] = ImageFont.truetype(path, 32)

        def render(c):
            im = Image.new("L", (72, 72), 0)
            ImageDraw.Draw(im).text((8, 8), c, font=font, fill=255)
            return im.tobytes()
        tofu = _GLYPH.get((path, None))
        if tofu is None:
            tofu = _GLYPH[(path, None)] = render("\uffff")
        img = render(ch)
        ok = img != tofu and any(img)
    except Exception:  # noqa
        ok = False
    _GLYPH[key] = ok
    return ok


def choose_font(pref, text):
    """Chon font ve DUOC het chu trong text (vd. tieng Viet can font co dau day du; Comic Sans thi khong)."""
    chars = {c for c in text if ord(c) > 127 and not c.isspace()}
    cands = font_candidates(pref)
    if not cands:
        return None
    if not chars:
        return cands[0]
    best, bestn = cands[0], -1
    for p in cands:
        n = sum(has_glyph(p, c) for c in chars)
        if n == len(chars):
            return p
        if n > bestn:
            best, bestn = p, n
    return best


IMG_EXT = (".png", ".jpg", ".jpeg", ".webp", ".bmp")
VI_SAMPLE = "ăơưđạảấầệịộờợụữỹ"


def natural_key(s):
    """Sap xep theo so thu tu trang: 2 < 10 (khong phai '10' < '2'), ca ten thu muc chuong (ch2 < ch10)."""
    return [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", s.replace("\\", "/").lower())]


def list_images(folder, recursive=True):
    """Liet ke anh trong thu muc (ke ca thu muc con), da sap xep theo so trang. Tra ve duong dan tuong doi."""
    out = []
    if recursive:
        for root, _, files in os.walk(folder):
            for f in files:
                if f.lower().endswith(IMG_EXT):
                    out.append(os.path.relpath(os.path.join(root, f), folder).replace("\\", "/"))
    else:
        out = [f for f in os.listdir(folder) if f.lower().endswith(IMG_EXT)]
    return sorted(out, key=natural_key)


_FONTLIST = {}


def list_fonts(target="vi"):
    """Quet font .ttf/.otf; danh dau font nao ve du dau (tieng Viet) de nguoi dung chon truoc khi dich."""
    if target in _FONTLIST:
        return _FONTLIST[target]
    files, seen = [], set()
    for d in [os.path.join(HERE, "fonts")] + FONT_DIRS:
        if os.path.isdir(d):
            for f in sorted(os.listdir(d)):
                p = os.path.join(d, f)
                if f.lower().endswith((".ttf", ".otf")) and p not in seen:
                    seen.add(p)
                    files.append(p)
    chars = (VI_SAMPLE + VI_SAMPLE.upper()) if target == "vi" else "éñçã"
    out = []
    for p in files:
        try:
            nm = ImageFont.truetype(p, 20).getname()
        except Exception:  # noqa
            continue
        label = nm[0] + ((" " + nm[1]) if nm[1] and nm[1].lower() != "regular" else "")
        out.append({"path": p, "name": label, "ok": all(has_glyph(p, c) for c in chars)})
    out.sort(key=lambda x: (not x["ok"], x["name"].lower()))
    _FONTLIST[target] = out
    return out


_PREV = {}


def font_preview(path, target="vi"):
    """Anh xem truoc 1 font (PNG bytes)."""
    k = (path, target)
    if k not in _PREV:
        text = "TÔI ĐÃ TRUY CẬP ĐƯỢC RỒI! Abc 123" if target == "vi" else "The quick brown fox 123"
        im = Image.new("RGB", (380, 34), "white")
        try:
            ImageDraw.Draw(im).text((6, 4), text, font=ImageFont.truetype(path, 22), fill=(20, 20, 20))
        except Exception:  # noqa
            pass
        b = io.BytesIO()
        im.save(b, "PNG")
        _PREV[k] = b.getvalue()
    return _PREV[k]


def norm_text(t):
    """Chuan hoa ban dich: ky tu HTML, dau tieng Viet dang to hop (NFD) -> NFC, bo ky tu vo hinh."""
    t = html.unescape(t or "")
    t = unicodedata.normalize("NFC", t)
    return re.sub("[\u200b\u200c\u200d\u2060\ufeff]", "", t).strip()


def use_cuda(cfg=None):
    """PyTorch (EasyOCR, manga-ocr, YOLO + CRAFT, RF-DETR) co dung GPU NVIDIA khong. device: auto | cpu."""
    if ((cfg or {}).get("device") or "auto") == "cpu":
        return False
    try:
        import torch
        return bool(torch.cuda.is_available())
    except Exception:  # noqa
        return False


def gpu_info():
    """Phat hien phan cung: GPU NVIDIA, card man hinh khac, PyTorch dang la ban CPU hay CUDA."""
    info = {"nvidia": [], "adapters": [], "torch": "", "cuda": False, "cuda_name": ""}
    fl = 0x08000000 if os.name == "nt" else 0
    try:
        o = subprocess.run(["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader"],
                           capture_output=True, text=True, timeout=8, creationflags=fl)
        if o.returncode == 0:
            info["nvidia"] = [x.strip() for x in o.stdout.splitlines() if x.strip()]
    except Exception:  # noqa
        pass
    if os.name == "nt":
        try:
            o = subprocess.run(["powershell", "-NoProfile", "-Command", "(Get-CimInstance Win32_VideoController).Name"],
                               capture_output=True, text=True, timeout=15, creationflags=fl)
            info["adapters"] = [x.strip() for x in o.stdout.splitlines() if x.strip()]
        except Exception:  # noqa
            pass
    try:
        import torch
        info["torch"] = torch.__version__
        info["cuda"] = bool(torch.cuda.is_available())
        if info["cuda"]:
            info["cuda_name"] = torch.cuda.get_device_name(0)
    except Exception as e:  # noqa
        info["torch"] = "(lỗi: %s)" % e
    return info


OCR_PRESETS = {
    "qwen3vl-2b": "Qwen/Qwen3-VL-2B-Instruct-GGUF",
    "glm-ocr-0.9b": "ggml-org/GLM-OCR-GGUF",
}
OCR_DEFAULT_PRESET = "qwen3vl-2b"
OCR_GLM_PRESET = "glm-ocr-0.9b"
OCR_PROMPT = ("This image is a crop from a comic/manga page (speech bubble, caption or sound text). Transcribe ALL the text exactly as printed, "
              "in reading order, as one continuous line (join line breaks with a single space). Keep punctuation exactly (? ! ... , . -). "
              "In English comic lettering the pronoun I is a capital letter I, never the digit 1, a slash or a bar. "
              "Do not translate, explain or add quotes. If there is no readable text, reply with nothing.")


def download_ocr_model(preset, say=print):
    """Tai dung cap GGUF + mmproj cua model OCR da chon. Khong tu y fallback sang model khac."""
    from huggingface_hub import list_repo_files, hf_hub_download
    repo = OCR_PRESETS.get(preset)
    if not repo:
        raise ValueError("Model OCR khong duoc ho tro: %s" % preset)

    gg = [f for f in list_repo_files(repo) if f.lower().endswith(".gguf") and "-of-" not in f.lower()]
    mm = [f for f in gg if "mmproj" in f.lower()]
    main = [f for f in gg if "mmproj" not in f.lower()]

    def pick(lst, prefs):
        for pref in prefs:
            for name in lst:
                if pref in name.lower():
                    return name
        return lst[0] if lst else None

    # Uu tien Q4_K_M de nhe VRAM; repo GLM-OCR chinh thuc hien co Q8_0/F16
    # nen tu dong chon Q8_0 khi khong co ban Q4.
    main_prefs = ["q4_k_m", "q4_k_s", "q8_0", "f16", "bf16"]
    fm, fp = pick(main, main_prefs), pick(mm, ["q8_0", "f16", "bf16"])
    if not fm or not fp:
        raise RuntimeError("Repo %s khong co du cap GGUF model/mmproj tuong thich." % repo)

    d = os.path.join(HERE, "models", repo.split("/")[-1])
    os.makedirs(d, exist_ok=True)
    say("Đang tải model OCR %s từ %s…" % (fm, repo))
    a = hf_hub_download(repo, fm, local_dir=d)
    say("Đang tải vision projector %s…" % fp)
    b = hf_hub_download(repo, fp, local_dir=d)
    if not os.path.isfile(a) or not os.path.isfile(b):
        raise RuntimeError("Tai model OCR chua day du: khong tim thay file model hoac mmproj sau khi tai.")
    return a, b, repo


def chat_completion(c, messages, timeout=300):
    """Goi API kieu OpenAI (Ollama, LM Studio, llama.cpp server, vLLM...)."""
    if not (c.get("model") or "").strip():
        raise RuntimeError("Chưa chọn tên model trong Cài đặt")
    headers = {"Content-Type": "application/json"}
    if c.get("key"):
        headers["Authorization"] = "Bearer " + c["key"]
    body = {"model": c["model"], "messages": messages, "temperature": c.get("temperature", 0.3), "stream": False}
    if c.get("max_tokens"):
        body["max_tokens"] = c["max_tokens"]
    if c.get("reasoning") in ("none", "low", "medium", "high"):
        body["reasoning_effort"] = c["reasoning"]
    req = urllib.request.Request(c["endpoint"].rstrip("/") + "/chat/completions", data=json.dumps(body).encode("utf-8"), headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            d = json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raise RuntimeError("Model local trả lỗi HTTP %s: %s" % (e.code, e.read().decode("utf-8", "replace")[:200]))
    except Exception as e:  # noqa
        raise RuntimeError("Không kết nối được %s (%s). Đã bật Ollama/LM Studio chưa?" % (c["endpoint"], e))
    out = d["choices"][0]["message"]["content"] or ""
    return re.sub(r"<think>.*?</think>", "", out, flags=re.S).strip()


def list_models(endpoint, key=""):
    h = {"Authorization": "Bearer " + key} if key else {}
    with urllib.request.urlopen(urllib.request.Request(endpoint.rstrip("/") + "/models", headers=h), timeout=8) as r:
        return [m["id"] for m in json.loads(r.read().decode("utf-8")).get("data", [])]


# ------------------------------------------------------------------ Google Translate (free endpoint)
class Skip(Exception):
    """Backend khong ap dung cho yeu cau nay (khong tinh la loi)."""


def load_proxy():
    f = os.path.join(HERE, "proxy.txt")
    if os.path.exists(f):
        p = open(f, encoding="utf-8").read().strip()
        if p:
            urllib.request.install_opener(urllib.request.build_opener(urllib.request.ProxyHandler({"http": p, "https": p})))


load_proxy()


def parse_gt(data):
    if isinstance(data, dict):
        return "".join(x.get("trans", "") for x in data.get("sentences", []))
    if isinstance(data, list) and data:
        d0 = data[0]
        if isinstance(d0, list) and d0 and isinstance(d0[0], list):
            return "".join(p[0] for p in d0 if p and p[0])
        if isinstance(d0, str):
            return d0
        if isinstance(d0, list) and d0 and isinstance(d0[0], str):
            return d0[0]
    raise ValueError("Phản hồi Google không đọc được")


class ContextualTranslationMixin:
    """Dich mot nhom OCR lien tuc trong cung van ban, kem mot cua so hoi thoai truoc do.

    Google/Microsoft khong co prompt hay bo nho hoi thoai rieng. Mixin nay chi dua cac
    bong bong lien tiep vao CUNG mot van ban dich, dung marker de tach ket qua an toan.
    Neu provider lam mat marker, no quay ve translate_many() cu.
    """
    CONTEXT_GROUP_SIZE = 4
    CONTEXT_HISTORY_SIZE = 3
    CONTEXT_MAX_CHARS = 1800

    def _init_context_cache(self, filename):
        self.context_cache = {}
        self.context_cache_path = os.path.join(HERE, filename)
        self.context_cache_lock = threading.Lock()
        try:
            with open(self.context_cache_path, encoding="utf-8") as f:
                for digest, target, source, outputs in json.load(f):
                    if isinstance(outputs, list) and all(isinstance(x, str) for x in outputs):
                        self.context_cache[(digest, target, source)] = outputs
        except Exception:  # noqa
            pass

    def _save_context_cache(self):
        try:
            with self.context_cache_lock:
                items = [[key[0], key[1], key[2], value]
                         for key, value in list(self.context_cache.items())[-5000:] if value]
                temporary = self.context_cache_path + ".tmp"
                with open(temporary, "w", encoding="utf-8") as f:
                    json.dump(items, f, ensure_ascii=False)
                os.replace(temporary, self.context_cache_path)
        except Exception:  # noqa
            pass

    @staticmethod
    def _context_block(context, current):
        lines = []
        for index, text in enumerate(list(context) + list(current)):
            # Marker machine-readable, khong phai noi dung hoi thoai.
            lines.append("[[MTX%04d]] %s" % (index, text))
        return "\n".join(lines)

    @staticmethod
    def _parse_context_block(translated, expected_count):
        """Lay tung dong dich theo marker; tra None neu marker bi mat/bi sua."""
        if not isinstance(translated, str) or not translated.strip():
            return None
        marker = re.compile(
            r"(?:\[\s*\[\s*|⟦\s*|【\s*|〔\s*)MTX\s*0*(\d{4})"
            r"\s*(?:\]\s*\]|⟧|】|〕)", re.IGNORECASE
        )
        matches = list(marker.finditer(translated))
        if len(matches) != expected_count:
            return None
        found = {}
        for pos, match in enumerate(matches):
            try:
                index = int(match.group(1))
            except (TypeError, ValueError):
                return None
            if index in found:
                return None
            end = matches[pos + 1].start() if pos + 1 < len(matches) else len(translated)
            value = translated[match.end():end].strip()
            # Bo mot dau phan cach neu dich vu dua marker ra thanh dong rieng.
            value = re.sub(r"^[\s:：\-–—]+", "", value).strip()
            if not value:
                return None
            found[index] = value
        if set(found) != set(range(expected_count)):
            return None
        return [found[i] for i in range(expected_count)]

    def _translate_context_block(self, text, tl, sl):
        """Provider con lop phai dinh nghia."""
        raise NotImplementedError

    def _translate_context_lines(self, history, candidate, tl, sl):
        """Du phong khi marker bi lam mat: gui moi bong bong 1 dong, nhan lai DUNG so dong thi moi nhan; khong thi bo (None)."""
        try:
            if any("\n" in x for x in list(history) + list(candidate)):
                return None
            lines = [x.strip() for x in str(self._translate_context_block("\n".join(list(history) + list(candidate)), tl, sl)).split("\n")]
            lines = [x for x in lines if x]
            if len(lines) != len(history) + len(candidate):
                return None
            return lines[len(history):]
        except Exception:  # noqa
            return None

    def translate_contextual_many(self, texts, tl="vi", sl="auto", context=None, fresh=False):
        """Dich toi da 4 bong bong lien tiep voi toi da 3 bong bong truoc lam context.

        Output giu dung thu tu/input length. Cache duoc khoa theo ca context + nhom cau,
        khong dung chung cache dich cau doc lap vi cung mot cau co the co nghia khac.
        """
        clean = [" ".join(str(value or "").split()) for value in texts]
        result = [""] * len(clean)
        valid = [(index, value) for index, value in enumerate(clean) if value]
        history = [" ".join(str(value or "").split()) for value in (context or []) if str(value or "").strip()]
        history = history[-self.CONTEXT_HISTORY_SIZE:]
        cursor = 0

        while cursor < len(valid):
            candidate_rows = valid[cursor:cursor + self.CONTEXT_GROUP_SIZE]
            candidate = [value for _, value in candidate_rows]
            local_history = list(history)

            # Giam context cu truoc, sau do giam kich thuoc nhom de khong vuot gioi han endpoint.
            while candidate:
                block = self._context_block(local_history, candidate)
                if len(block) <= self.CONTEXT_MAX_CHARS:
                    break
                if local_history:
                    local_history.pop(0)
                elif len(candidate) > 1:
                    candidate.pop()
                    candidate_rows = candidate_rows[:len(candidate)]
                else:
                    break

            if not candidate:
                break

            # Mot cau don le khong co context thi giu nguyen duong dich/cache hien tai.
            if len(candidate) == 1 and not local_history:
                translated_current = self.translate_many(candidate, tl, sl, fresh=fresh)
            elif len(self._context_block(local_history, candidate)) > self.CONTEXT_MAX_CHARS:
                translated_current = self.translate_many(candidate, tl, sl, fresh=fresh)
            else:
                block = self._context_block(local_history, candidate)
                digest = hashlib.sha256(block.encode("utf-8")).hexdigest()
                cache_key = (digest, tl, sl)
                with self.context_cache_lock:
                    if fresh:
                        self.context_cache.pop(cache_key, None)
                    cached = self.context_cache.get(cache_key)
                if cached is not None and len(cached) == len(candidate):
                    translated_current = list(cached)
                else:
                    parsed = None
                    try:
                        translated_block = self._translate_context_block(block, tl, sl)
                        parsed_all = self._parse_context_block(translated_block, len(local_history) + len(candidate))
                        if parsed_all is not None:
                            parsed = parsed_all[len(local_history):]
                    except Exception:  # noqa
                        parsed = None
                    if parsed is None or len(parsed) != len(candidate):
                        parsed = self._translate_context_lines(local_history, candidate, tl, sl)  # du phong 1: tach theo dong
                    if parsed is None or len(parsed) != len(candidate):
                        # Marker bi endpoint bien doi: fallback an toan, khong map sai bong bong.
                        translated_current = self.translate_many(candidate, tl, sl, fresh=fresh)
                    else:
                        translated_current = parsed
                        with self.context_cache_lock:
                            self.context_cache[cache_key] = list(translated_current)
                        self._save_context_cache()

            if len(translated_current) != len(candidate):
                raise RuntimeError("Context translation trả về sai số lượng đoạn.")
            for (original_index, _), translated in zip(candidate_rows, translated_current):
                result[original_index] = str(translated or "").strip()

            history.extend(candidate)
            history = history[-self.CONTEXT_HISTORY_SIZE:]
            cursor += len(candidate)

        return result


class GTranslate(ContextualTranslationMixin):
    UA = ["Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
          "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:125.0) Gecko/20100101 Firefox/125.0"]
    LINGVA = ["https://lingva.ml", "https://lingva.garudalinux.org", "https://translate.plausibility.cloud"]

    # The key below is the public client key embedded in the user-supplied
    # Immersive Translate 1.36.4 extension. It is not a private user credential;
    # Google may restrict or rotate it, so legacy Google/Edge fallbacks remain.
    GOOGLE_BROWSER_API_URL = "https://translate-pa.googleapis.com/v1/translateHtml"
    GOOGLE_BROWSER_API_KEY = os.environ.get("MANGATRANS_GOOGLE_BROWSER_KEY", "").strip()
    GOOGLE_LANGUAGE_MAP = {"ja": "jp", "ko": "kr", "zh": "zh", "zh-CN": "zh", "zh-TW": "zh-TW",
                           "pt-BR": "pt"}
    GOOGLE_BROWSER_MAX_ITEMS = 50
    GOOGLE_BROWSER_MAX_GROUP_CHARS = 1800

    def __init__(self, notify=None, only=None):
        self.cache, self.last, self.cur, self.cool = {}, 0.0, 0, {}
        self.notify = notify or (lambda s: None)
        self.lock = threading.Lock()
        self.browser_api_enabled = bool(self.GOOGLE_BROWSER_API_KEY) and not only
        self.browser_api_cool_until = 0.0
        self.browser_api_failures = 0
        self.backends = [
            ("Google gtx", self._gtx("https://translate.googleapis.com/translate_a/single", {"client": "gtx", "dt": "t"})),
            ("Google batch", self._batch),
            ("Google chrome-ext", self._gtx("https://clients5.google.com/translate_a/t", {"client": "dict-chrome-ex"})),
            ("Google mobile", self._mobile),
            ("Google web", self._gtx("https://translate.google.com/translate_a/single", {"client": "gtx", "dt": "t"})),
            ("Microsoft Edge", self._edge),
        ] + [("Lingva " + u.split("//")[1], self._lingva(u)) for u in self.LINGVA] + [("MyMemory", self._mymemory)]
        self.edge_tok, self.edge_t = "", 0.0
        if only:
            self.backends = [b for b in self.backends if b[0] in only]
        # cache luu o dia (nhu _AutoGeneratedTranslations.txt cua XUnity): cau da dich thi khong goi mang lai, ke ca sau khi tat app
        cache_name = "edge" if only else "google_browser"
        self.path = os.path.join(HERE, "translate_cache_%s.json" % cache_name)
        self._load()
        self._init_context_cache("translate_context_cache_google.json")

    # ---- backends
    def _get(self, url):
        req = urllib.request.Request(url, headers={"User-Agent": random.choice(self.UA), "Accept-Language": "en-US,en;q=0.9"})
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.read().decode("utf-8", "replace")

    def _gtx(self, url, base):
        def f(text, tl, sl):
            q = urllib.parse.urlencode(dict(base, sl=sl, tl=tl, q=text))
            return parse_gt(json.loads(self._get(url + "?" + q)))
        return f

    def _web_ctx(self):
        """Lay f.sid / bl tu trang translate.google.com nhu trinh duyet (XUnity GoogleTranslateV2 cung lam vay); loi thi dung gia tri du phong."""
        if getattr(self, "_ctx", None) and time.time() - self._ctx_t < 1800:
            return self._ctx
        sid, bl = "", "boq_translate-webserver_20210323.10_p0"
        try:
            page = self._get("https://translate.google.com/")
            m = re.search(r'"FdrFJe":"(-?\d+)"', page)
            sid = m.group(1) if m else ""
            m = re.search(r'"cfb2h":"(boq_[^"]+)"', page)
            bl = m.group(1) if m else bl
        except Exception:  # noqa
            pass
        if not sid:
            sid = str(random.randint(-9 * 10 ** 18, 9 * 10 ** 18))
        self._ctx, self._ctx_t = (sid, bl), time.time()
        return self._ctx

    def _batch(self, text, tl, sl):
        """Giong cach trang web translate.google.com goi (batchexecute)."""
        if "\n" in text:
            raise Skip()
        inner = json.dumps([[text, sl, tl, True], [None]], ensure_ascii=False)
        freq = json.dumps([[["MkEWBc", inner, None, "generic"]]], ensure_ascii=False)
        sid, bl = self._web_ctx()
        self._reqn = getattr(self, "_reqn", 0) + 1
        url = "https://translate.google.com/_/TranslateWebserverUi/data/batchexecute?" + urllib.parse.urlencode(
            {"rpcids": "MkEWBc", "source-path": "/", "f.sid": sid, "bl": bl, "hl": "en-US", "soc-app": "1", "soc-platform": "1",
             "soc-device": "1", "_reqid": str(random.randint(1000, 9999) + 100000 * self._reqn), "rt": "c"})
        req = urllib.request.Request(url, data=urllib.parse.urlencode({"f.req": freq}).encode(), headers={
            "User-Agent": random.choice(self.UA), "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8",
            "X-Same-Domain": "1", "Origin": "https://translate.google.com", "Referer": "https://translate.google.com/",
            "Accept-Language": "en-US,en;q=0.9"})
        with urllib.request.urlopen(req, timeout=20) as r:
            raw = r.read().decode("utf-8", "replace")
        for line in raw.split("\n"):
            if line.startswith('[["wrb.fr"'):
                segs = json.loads(json.loads(line)[0][2])[1][0][0][5]
                return "".join(x[0] for x in segs if x and x[0])
        raise ValueError("phản hồi lạ")

    def _edge(self, text, tl, sl):
        """Microsoft Translator qua token mien phi cua trinh duyet Edge (khong dinh chan cua Google)."""
        if time.time() - self.edge_t > 480 or not self.edge_tok:
            self.edge_tok = self._get("https://edge.microsoft.com/translate/auth").strip()
            self.edge_t = time.time()
        p = {"api-version": "3.0", "to": {"zh": "zh-Hans"}.get(tl, tl)}
        if sl != "auto":
            p["from"] = {"zh": "zh-Hans"}.get(sl, sl)
        req = urllib.request.Request("https://api.cognitive.microsofttranslator.com/translate?" + urllib.parse.urlencode(p),
                                     data=json.dumps([{"Text": text}]).encode("utf-8"),
                                     headers={"User-Agent": random.choice(self.UA), "Authorization": "Bearer " + self.edge_tok,
                                              "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.loads(r.read().decode("utf-8"))[0]["translations"][0]["text"]

    def _mobile(self, text, tl, sl):
        page = self._get("https://translate.google.com/m?" + urllib.parse.urlencode({"sl": sl, "tl": tl, "hl": "en", "q": text}))
        m = re.search(r'class="result-container">(.*?)</div>', page, re.S)
        if not m:
            raise ValueError("không đọc được trang")
        return html.unescape(m.group(1)).strip()

    def _lingva(self, base):
        def f(text, tl, sl):
            d = json.loads(self._get("%s/api/v1/%s/%s/%s" % (base, sl, tl, urllib.parse.quote(text, safe=""))))
            if not d.get("translation"):
                raise ValueError("rỗng")
            return d["translation"]
        return f

    def _mymemory(self, text, tl, sl):
        if len(text.encode("utf-8")) > 480:
            raise Skip()
        q = urllib.parse.urlencode({"q": text, "langpair": "%s|%s" % ("Autodetect" if sl == "auto" else sl, tl)})
        return json.loads(self._get("https://api.mymemory.translated.net/get?" + q))["responseData"]["translatedText"]

    def _browser_batch(self, texts, tl, sl):
        """Batch translation qua Google Browser API giong extension 1.36.4.

        Endpoint nay khong phai Cloud Translation API cong khai/bao dam on dinh.
        Vi vay caller luon co fallback sang cac backend Google/Edge cu.
        """
        if not texts:
            return []
        if len(texts) > self.GOOGLE_BROWSER_MAX_ITEMS:
            raise ValueError("Google Browser API nhận tối đa %d đoạn mỗi request." % self.GOOGLE_BROWSER_MAX_ITEMS)
        if sum(len(t) for t in texts) > self.GOOGLE_BROWSER_MAX_GROUP_CHARS:
            raise ValueError("Tổng văn bản trong request vượt %d ký tự." % self.GOOGLE_BROWSER_MAX_GROUP_CHARS)
        if any(len(t) > self.GOOGLE_BROWSER_MAX_GROUP_CHARS for t in texts):
            raise ValueError("Có đoạn văn vượt giới hạn nhóm Google Browser API.")

        source = self.GOOGLE_LANGUAGE_MAP.get(sl, sl or "auto")
        target = self.GOOGLE_LANGUAGE_MAP.get(tl, tl)
        # Protocol observed in the supplied extension: [[[texts], from, to], "te_lib"].
        payload = [[list(texts), source, target], "te_lib"]
        req = urllib.request.Request(
            self.GOOGLE_BROWSER_API_URL,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={
                "Content-Type": "application/json+protobuf",
                "X-Goog-Api-Key": self.GOOGLE_BROWSER_API_KEY,
                "User-Agent": self.UA[0],
                "Accept": "*/*",
                "Accept-Language": "en-US,en;q=0.9",
                "Origin": "https://translate.google.com",
                "Referer": "https://translate.google.com/",
            },
            method="POST",
        )
        last_error = None
        for attempt in range(3):  # retry=2, like the extension
            try:
                with urllib.request.urlopen(req, timeout=15) as response:
                    raw = response.read().decode("utf-8", "replace")
                data = json.loads(raw)
                rows = data[0] if isinstance(data, list) and data and isinstance(data[0], list) else data
                if not isinstance(rows, list) or len(rows) != len(texts):
                    raise ValueError("Google Browser API trả về %s kết quả cho %s đoạn." % (
                        len(rows) if isinstance(rows, list) else "không hợp lệ", len(texts)))
                translated = []
                for row in rows:
                    value = row[0] if isinstance(row, list) and row else row
                    if not isinstance(value, str):
                        raise ValueError("Google Browser API trả về dữ liệu dịch không hợp lệ.")
                    value = value.replace("％3C", "&lt;").replace("％3E", "&gt;")
                    translated.append(html.unescape(value))
                if any(not value.strip() for value in translated):
                    raise ValueError("Google Browser API trả về đoạn dịch rỗng.")
                return translated
            except urllib.error.HTTPError as exc:
                last_error = exc
                # A key restriction / API denial is unlikely to heal by retrying.
                if exc.code in (400, 401, 403, 404):
                    break
                if exc.code not in (408, 425, 429, 500, 502, 503, 504):
                    break
            except (TimeoutError, urllib.error.URLError, json.JSONDecodeError) as exc:
                last_error = exc
            except Exception as exc:  # noqa
                last_error = exc
                break
            if attempt < 2:
                time.sleep(1.0 * (attempt + 1))
        raise RuntimeError("Google Browser API: %s" % (last_error or "request thất bại"))

    def _browser_backoff(self, exc):
        self.browser_api_failures += 1
        code = getattr(exc, "code", None)
        if code == 429:
            delay = 90
        elif code in (400, 401, 403, 404):
            delay = 900
        else:
            delay = min(15 * (2 ** min(self.browser_api_failures - 1, 3)), 120)
        self.browser_api_cool_until = time.time() + delay

    # ---- cache tren dia
    def _load(self):
        try:
            with open(self.path, encoding="utf-8") as f:
                for t, tl, sl, out in json.load(f):
                    if out:
                        self.cache[(t, tl, sl)] = out
        except Exception:  # noqa
            pass

    def _save(self):
        try:
            items = [[k[0], k[1], k[2], v] for k, v in list(self.cache.items())[-20000:] if v]
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(items, f, ensure_ascii=False)
            os.replace(tmp, self.path)
        except Exception:  # noqa
            pass

    # ---- core
    def _throttle(self):
        wait = 0.8 + random.random() * 0.5 - (time.time() - self.last)
        if wait > 0:
            time.sleep(wait)

    def _request(self, text, tl, sl):
        errs, n = [], len(self.backends)
        for rnd in range(2):
            for i in [(self.cur + k) % n for k in range(n)]:
                name, fn = self.backends[i]
                if rnd == 0 and self.cool.get(i, 0) > time.time():
                    continue
                self._throttle()
                try:
                    r = fn(text, tl, sl)
                    self.last, self.cur = time.time(), i
                    if r.strip():
                        return r
                    raise ValueError("kết quả rỗng")
                except Skip:
                    continue
                except urllib.error.HTTPError as e:
                    self.last = time.time()
                    errs.append("%s: HTTP %s" % (name, e.code))
                    self.cool[i] = time.time() + (90 if e.code in (429, 503, 403) else 20)
                except Exception as e:  # noqa
                    self.last = time.time()
                    errs.append("%s: %s" % (name, e))
                    self.cool[i] = time.time() + 20
                self.notify("%s lỗi, chuyển nguồn dịch khác…" % name)
            if rnd == 0:
                self.notify("Các nguồn dịch đang bận, chờ 10s rồi thử lại…")
                time.sleep(10)
        msg = "Không dịch được. Chi tiết: " + "; ".join(errs[-10:])
        try:
            with open(os.path.join(HERE, "translate_error.log"), "a", encoding="utf-8") as lf:
                lf.write(time.strftime("%Y-%m-%d %H:%M:%S ") + msg + "\n")
        except Exception:  # noqa
            pass
        raise RuntimeError(msg)

    def diagnose(self):
        out = []
        if self.browser_api_enabled:
            try:
                translated = self._browser_batch(["Hello, how are you?"], "vi", "auto")
                out.append("OK    Google Browser API -> %s" % translated[0][:40])
            except Exception as e:  # noqa
                out.append("LỖI   Google Browser API: %s" % e)
        for name, fn in self.backends:
            try:
                out.append("OK    %s -> %s" % (name, fn("Hello, how are you?", "vi", "auto")[:40]))
            except urllib.error.HTTPError as e:
                out.append("LỖI   %s: HTTP %s" % (name, e.code))
            except Exception as e:  # noqa
                out.append("LỖI   %s: %s" % (name, e))
            time.sleep(1)
        return "\n".join(out)

    def _translate_context_block(self, text, tl, sl):
        """Dich mot khoi hoi thoai duy nhat de provider thay duoc cac cau ke nhau."""
        if self.browser_api_enabled and time.time() >= self.browser_api_cool_until:
            try:
                self._throttle()
                translated = self._browser_batch([text], tl, sl)[0]
                self.last = time.time()
                self.browser_api_failures = 0
                self.browser_api_cool_until = 0.0
                return translated
            except Exception as exc:  # noqa
                self.last = time.time()
                self._browser_backoff(exc)
                self.notify("Google Browser API không dịch được nhóm ngữ cảnh (%s); thử nguồn dự phòng…" % exc)
        self._throttle()
        return self._request(text, tl, sl)

    def translate_many(self, texts, tl="vi", sl="auto", fresh=False, page=None):
        """Translate OCR segments in batches; preserve input order and cache each segment."""
        with self.lock:
            clean = [" ".join(str(t or "").split()) for t in texts]
            if fresh:
                for text in set(clean):
                    self.cache.pop((text, tl, sl), None)

            # Deduplicate uncached segments in this page, then map results back to every index.
            unique = []
            seen = set()
            for text in clean:
                key = (text, tl, sl)
                if text and key not in self.cache and text not in seen:
                    unique.append(text)
                    seen.add(text)

            chunks, current, size = [], [], 0
            for text in unique:
                # Very long OCR paragraphs are delegated to the legacy backend rather than
                # being cut in the middle of a sentence for the browser endpoint.
                if len(text) > self.GOOGLE_BROWSER_MAX_GROUP_CHARS:
                    if current:
                        chunks.append((current, True))
                        current, size = [], 0
                    chunks.append(([text], False))
                    continue
                if current and (size + len(text) > self.GOOGLE_BROWSER_MAX_GROUP_CHARS or
                                len(current) >= self.GOOGLE_BROWSER_MAX_ITEMS):
                    chunks.append((current, True))
                    current, size = [], 0
                current.append(text)
                size += len(text) + 1
            if current:
                chunks.append((current, True))

            for chunk, browser_eligible in chunks:
                translated = None
                if (browser_eligible and self.browser_api_enabled and
                        time.time() >= self.browser_api_cool_until):
                    try:
                        self._throttle()
                        translated = self._browser_batch(chunk, tl, sl)
                        self.last = time.time()
                        self.browser_api_failures = 0
                        self.browser_api_cool_until = 0.0
                    except Exception as exc:  # noqa
                        self.last = time.time()
                        self._browser_backoff(exc)
                        self.notify("Google Browser API chưa dùng được (%s); chuyển sang nguồn dự phòng…" % exc)

                # Fallback preserves the former Google gtx / Chrome / Web / Edge providers.
                if translated is None:
                    if len(chunk) > 1:
                        try:
                            joined = self._request("\n".join(chunk), tl, sl)
                            split = joined.splitlines()
                            if len(split) == len(chunk):
                                translated = [line.strip() for line in split]
                        except Exception:  # noqa
                            translated = None
                    if translated is None:
                        translated = [self._request(text, tl, sl) for text in chunk]

                if len(translated) != len(chunk):
                    raise RuntimeError("Engine dịch trả về sai số lượng đoạn văn.")
                for text, output in zip(chunk, translated):
                    if output and output.strip():
                        self.cache[(text, tl, sl)] = output.strip()
                    else:
                        raise RuntimeError("Google Translate trả về kết quả rỗng.")

            if unique:
                self._save()
            return [self.cache.get((text, tl, sl), "") if text else "" for text in clean]

    def translate(self, text, tl="vi", sl="auto"):
        return self.translate_many([text], tl, sl)[0]


class MicrosoftEdgeTranslate(ContextualTranslationMixin):
    """Microsoft Edge Translator endpoint used by the supplied browser extension.

    Protocol: POST /translate/translatetext with a JSON array of plain strings.
    It is different from the Azure Translator API and does not use the old
    /translate/auth bearer-token flow.
    """
    URL = "https://edge.microsoft.com/translate/translatetext"
    MAX_TEXT_LENGTH = 1800
    MAX_ITEMS = 50
    REQUEST_TIMEOUT = 15
    RETRYABLE_STATUS = (408, 425, 429, 500, 502, 503, 504)
    LANGUAGE_MAP = {
        "auto": "", "zh": "zh-Hans", "zh-CN": "zh-Hans", "zh-TW": "zh-Hant",
        "zh-HK": "zh-Hant", "pt": "pt-PT", "pt-BR": "pt", "no": "nb",
        "bs": "bs-Latn", "ckb": "ku", "ku": "kmr", "bn": "bn-BD",
        "hmn": "mww", "fil": "fil", "tl": "fil", "sr-Latn": "sr-Latn",
        "sr-Cyrl": "sr-Cyrl", "yue": "yue", "wyw": "lzh", "otq": "otq",
        "tlh": "tlh", "yua": "yua", "bo": "bo", "km": "km", "ug": "ug",
    }

    def __init__(self, notify=None):
        self.notify = notify or (lambda message: None)
        self.lock = threading.Lock()
        self.last = 0.0
        self.cache = {}
        self.path = os.path.join(HERE, "translate_cache_microsoft_edge.json")
        self._load()
        self._init_context_cache("translate_context_cache_microsoft_edge.json")

    @classmethod
    def _language(cls, code):
        code = str(code or "auto").strip()
        if code.lower() == "auto":
            return ""
        mapped = cls.LANGUAGE_MAP.get(code)
        if mapped is not None:
            return mapped
        for source, target in cls.LANGUAGE_MAP.items():
            if source.lower() == code.lower():
                return target
        return code

    def _load(self):
        try:
            with open(self.path, encoding="utf-8") as f:
                for source, target, language, result in json.load(f):
                    if result:
                        self.cache[(source, target, language)] = result
        except Exception:  # noqa
            pass

    def _save(self):
        try:
            items = [[key[0], key[1], key[2], value]
                     for key, value in list(self.cache.items())[-20000:] if value]
            temporary = self.path + ".tmp"
            with open(temporary, "w", encoding="utf-8") as f:
                json.dump(items, f, ensure_ascii=False)
            os.replace(temporary, self.path)
        except Exception:  # noqa
            pass

    def _throttle(self):
        # Keep requests conservative; the extension's free Bing config uses a
        # request rate limit and the app processes manga pages in batches.
        delay = 0.8 + random.random() * 0.5 - (time.time() - self.last)
        if delay > 0:
            time.sleep(delay)

    def _translate_batch(self, texts, target, source):
        if not texts:
            return []
        if len(texts) > self.MAX_ITEMS:
            raise ValueError("Microsoft Edge nhận tối đa %d đoạn mỗi request." % self.MAX_ITEMS)
        for index, text in enumerate(texts, 1):
            if len(text) > self.MAX_TEXT_LENGTH:
                raise ValueError("Đoạn %d dài %d ký tự; giới hạn Edge Translator là %d." %
                                 (index, len(text), self.MAX_TEXT_LENGTH))

        source_code = self._language(source)
        target_code = self._language(target) or str(target)
        query = {"to": target_code, "isEnterpriseClient": "false"}
        if source_code:
            query["from"] = source_code
        url = self.URL + "?" + urllib.parse.urlencode(query)
        payload = json.dumps(list(texts), ensure_ascii=False).encode("utf-8")
        request = urllib.request.Request(
            url,
            data=payload,
            headers={
                "Accept": "*/*",
                "Content-Type": "application/json",
                # Browser fetch supplies a User-Agent automatically. Set a
                # normal desktop browser UA for the equivalent Python request.
                "User-Agent": GTranslate.UA[0],
            },
            method="POST",
        )

        last_error = None
        for attempt in range(3):  # retry=2, matching the extension
            try:
                with urllib.request.urlopen(request, timeout=self.REQUEST_TIMEOUT) as response:
                    raw = response.read().decode("utf-8", "replace")
                data = json.loads(raw)
                if not isinstance(data, list) or len(data) != len(texts):
                    count = len(data) if isinstance(data, list) else "không hợp lệ"
                    raise ValueError("Microsoft Edge trả về %s kết quả cho %s đoạn." %
                                     (count, len(texts)))
                translated = []
                for index, item in enumerate(data, 1):
                    value = None
                    if isinstance(item, dict):
                        rows = item.get("translations")
                        if isinstance(rows, list) and rows and isinstance(rows[0], dict):
                            value = rows[0].get("text")
                    if not isinstance(value, str) or not value.strip():
                        raise ValueError("Microsoft Edge trả về dữ liệu dịch không hợp lệ ở đoạn %d." % index)
                    translated.append(value)
                return translated
            except urllib.error.HTTPError as exc:
                detail = exc.read().decode("utf-8", "replace")[:500]
                last_error = RuntimeError("HTTP %s %s%s" %
                                          (exc.code, exc.reason, (": " + detail) if detail else ""))
                if exc.code not in self.RETRYABLE_STATUS:
                    break
                retry_after = exc.headers.get("Retry-After") if exc.headers else None
                try:
                    wait = min(10.0, max(1.0, float(retry_after))) if retry_after else float(attempt + 1)
                except (TypeError, ValueError):
                    wait = float(attempt + 1)
            except (TimeoutError, urllib.error.URLError, json.JSONDecodeError) as exc:
                last_error = exc
                wait = float(attempt + 1)
            except Exception as exc:  # noqa
                last_error = exc
                break
            if attempt < 2:
                time.sleep(wait)
        raise RuntimeError("Microsoft Edge Translator: %s" % (last_error or "request thất bại"))

    def _translate_context_block(self, text, tl, sl):
        """Microsoft nhận một phần tử là cả khối hội thoại, thay vì từng bong bóng rời."""
        self._throttle()
        translated = self._translate_batch([text], tl, sl)
        self.last = time.time()
        if not translated or not translated[0].strip():
            raise RuntimeError("Microsoft Edge trả về khối ngữ cảnh rỗng.")
        return translated[0]

    def translate_many(self, texts, tl="vi", sl="auto", fresh=False, page=None):
        with self.lock:
            clean = [str(value or "").strip() for value in texts]
            if fresh:
                for value in set(clean):
                    self.cache.pop((value, tl, sl), None)

            unique, seen = [], set()
            for value in clean:
                key = (value, tl, sl)
                if value and key not in self.cache and value not in seen:
                    unique.append(value)
                    seen.add(value)

            for start in range(0, len(unique), self.MAX_ITEMS):
                batch = unique[start:start + self.MAX_ITEMS]
                self._throttle()
                translated = self._translate_batch(batch, tl, sl)
                self.last = time.time()
                if len(translated) != len(batch):
                    raise RuntimeError("Microsoft Edge trả về sai số lượng đoạn dịch.")
                for source_text, target_text in zip(batch, translated):
                    self.cache[(source_text, tl, sl)] = target_text.strip()

            if unique:
                self._save()
            return [self.cache.get((value, tl, sl), "") if value else "" for value in clean]

    def translate(self, text, tl="vi", sl="auto"):
        return self.translate_many([text], tl, sl)[0]

    def diagnose(self):
        sample = "Hello, how are you?"
        result = self.translate(sample, "vi", "en")
        return "OK    Microsoft Edge Translator -> %s" % result[:120]


class GCloudTranslate:
    """Google Cloud Translation API v2 chinh thuc (can API key). Co han muc ro rang, khong bi chan nhu endpoint web."""
    URL = "https://translation.googleapis.com/language/translate/v2"

    def __init__(self, key, notify=None):
        self.key, self.cache, self.notify = (key or "").strip(), {}, notify or (lambda s: None)
        self.lock = threading.Lock()
        self.path = os.path.join(HERE, "translate_cache_gcloud.json")
        try:
            with open(self.path, encoding="utf-8") as f:
                for t, tl, sl, out in json.load(f):
                    self.cache[(t, tl, sl)] = out
        except Exception:  # noqa
            pass

    def _call(self, texts, tl, sl):
        body = {"q": texts, "target": {"zh": "zh-CN"}.get(tl, tl), "format": "text"}
        if sl != "auto":
            body["source"] = {"zh": "zh-CN"}.get(sl, sl)
        err = None
        for attempt in range(4):
            try:
                req = urllib.request.Request(self.URL + "?" + urllib.parse.urlencode({"key": self.key}),
                                             data=json.dumps(body).encode("utf-8"),
                                             headers={"Content-Type": "application/json; charset=utf-8"})
                with urllib.request.urlopen(req, timeout=30) as r:
                    return [x["translatedText"] for x in json.loads(r.read().decode("utf-8"))["data"]["translations"]]
            except urllib.error.HTTPError as e:
                detail = e.read().decode("utf-8", "replace")
                try:
                    detail = json.loads(detail)["error"]["message"]
                except Exception:  # noqa
                    pass
                err = "HTTP %s: %s" % (e.code, detail)
                if e.code not in (429, 500, 503):
                    break
            except Exception as e:  # noqa
                err = str(e)
            time.sleep(2 ** attempt)
        raise RuntimeError("Google Cloud Translation lỗi: %s" % err)

    def translate_many(self, texts, tl="vi", sl="auto", fresh=False, page=None):
        if not self.key:
            raise RuntimeError("Chưa nhập Google Cloud API key (Cài đặt → Model dịch).")
        with self.lock:
            clean = [" ".join(t.split()) for t in texts]
            if fresh:
                for t in clean:
                    self.cache.pop((t, tl, sl), None)
            todo = list(dict.fromkeys(t for t in clean if t and (t, tl, sl) not in self.cache))
            for i in range(0, len(todo), 100):
                part = todo[i:i + 100]
                for t, out in zip(part, self._call(part, tl, sl)):
                    self.cache[(t, tl, sl)] = html.unescape(out)
            if todo:
                try:
                    with open(self.path + ".tmp", "w", encoding="utf-8") as f:
                        json.dump([[k[0], k[1], k[2], v] for k, v in list(self.cache.items())[-20000:]], f, ensure_ascii=False)
                    os.replace(self.path + ".tmp", self.path)
                except Exception:  # noqa
                    pass
            return [self.cache.get((t, tl, sl), "") if t else "" for t in clean]

    def translate(self, text, tl="vi", sl="auto"):
        return self.translate_many([text], tl, sl)[0]


# ------------------------------------------------------------------ Detector
def make_tiles(h, w):
    """Trang scan dai (webtoon) bi thu nho khi dua vao model -> cat thanh nhieu doan chong nhau."""
    if h <= 1.6 * w:
        return [(0, h)]
    th, tiles, y = int(w * 1.4), [], 0
    step = int(th * 0.8)
    while True:
        y2 = min(h, y + th)
        tiles.append((y, y2))
        if y2 >= h:
            return tiles
        y += step


def box_inter(a, b):
    return max(0, min(a[2], b[2]) - max(a[0], b[0])) * max(0, min(a[3], b[3]) - max(a[1], b[1]))


def group_lines(lines, pad=4):
    """Gop cac dong chu (CRAFT) gan nhau thanh khoi chu (bong thoai)."""
    n = len(lines)
    par = list(range(n))

    def find(x):
        while par[x] != x:
            par[x] = par[par[x]]
            x = par[x]
        return x
    for a in range(n):
        for b in range(a + 1, n):
            A, B = lines[a], lines[b]
            ta, tb = min(A[2] - A[0], A[3] - A[1]), min(B[2] - B[0], B[3] - B[1])
            d = 0.9 * min(ta, tb) + 3
            gx = max(0, max(A[0], B[0]) - min(A[2], B[2]))
            gy = max(0, max(A[1], B[1]) - min(A[3], B[3]))
            if gx < d and gy < d:
                par[find(a)] = find(b)
    groups = {}
    for k in range(n):
        groups.setdefault(find(k), []).append(lines[k])
    out = []
    for g in groups.values():
        out.append([min(b[0] for b in g) - pad, min(b[1] for b in g) - pad, max(b[2] for b in g) + pad, max(b[3] for b in g) + pad])
    return out


class Detector:
    """Tim vung chu theo mot trong hai che do: YOLO + CRAFT hoac RF-DETR-Seg 2XLarge."""

    RFDETR_REPO = "meangrinch/rfdetr-seg-2xlarge-comic-layout"
    RFDETR_CLASSES = {0, 1, 2}  # speech_bubble, narration_block, sfx_text; bo qua frame=3
    RFDETR_THRESHOLD = 0.45

    def __init__(self, path="", mode="both", cuda=False):
        self.model, self.craft, self.path = None, None, path
        self.mode = "rfdetr" if mode == "rfdetr" else "both"
        self.cuda = bool(cuda)
        self.rf_predictor = None

    def load(self):
        if self.model:
            return
        from ultralytics import YOLO
        local = self.path or os.path.join(HERE, "models", "detector.pt")
        if os.path.exists(local):
            self.model = YOLO(local)
            return
        from huggingface_hub import hf_hub_download
        last = None
        for repo, fn in DETECTORS:
            try:
                self.model = YOLO(hf_hub_download(repo, fn))
                return
            except Exception as e:  # noqa
                last = e
        raise RuntimeError("Không tải được model detect YOLO (%s). Kiểm tra Internet hoặc file .pt." % last)

    def load_rfdetr(self):
        if self.rf_predictor is not None:
            return
        try:
            import torch
            from huggingface_hub import hf_hub_download
            from safetensors.torch import load_file
            from rfdetr import RFDETRSeg2XLarge
        except Exception as e:  # noqa
            raise RuntimeError("Thiếu thư viện RF-DETR. Hãy chạy run.bat để cài rfdetr và safetensors. Chi tiết: %s" % e)

        SAY("Đang chuẩn bị RF-DETR-Seg 2XLarge…")
        try:
            weights = hf_hub_download(self.RFDETR_REPO, "model.safetensors")
        except Exception as e:  # noqa
            raise RuntimeError("Không tải được trọng số RF-DETR từ Hugging Face. Kiểm tra kết nối Internet. Chi tiết: %s" % e)

        device = "cuda" if self.cuda and torch.cuda.is_available() else "cpu"
        dtype = "float16" if device == "cuda" else "float32"
        if device == "cpu":
            SAY("RF-DETR đang chạy bằng CPU; tốc độ sẽ chậm. Nên chọn YOLO + CRAFT nếu máy không có GPU NVIDIA CUDA.")

        try:
            SAY("Đang nạp trọng số RF-DETR-Seg 2XLarge…")
            model = RFDETRSeg2XLarge(
                pretrain_weights=None,
                num_classes=4,
                resolution=1056,
                positional_encoding_size=72,
                device=device,
            )
            state = load_file(weights, device="cpu")
            model.model.model.load_state_dict(state, strict=True)
            del state
            # Eager inference (compile=False) tranh CUDA Graph giu them VRAM cho mask full-frame.
            self.rf_predictor = model.inference(compile=False, dtype=dtype)
            # Predictor so huu ban sao doc lap cua trong so; bo model nguon de tiet kiem RAM.
            del model
        except Exception as e:  # noqa
            self.rf_predictor = None
            try:
                if device == "cuda":
                    torch.cuda.empty_cache()
            except Exception:  # noqa
                pass
            raise RuntimeError("Không khởi tạo được RF-DETR-Seg 2XLarge. Hãy cập nhật rfdetr, kiểm tra VRAM và thử lại. Chi tiết: %s" % e)

    def load_craft(self):
        if self.craft is None:
            import easyocr
            self.craft = easyocr.Reader(["en"], gpu=self.cuda, recognizer=False)

    def yolo_boxes(self, bgr):
        self.load()
        h, w = bgr.shape[:2]
        out = []
        for y1, y2 in make_tiles(h, w):
            res = self.model.predict(bgr[y1:y2], conf=0.15, imgsz=1024, verbose=False, device=0 if self.cuda else "cpu")[0]
            for b in res.boxes.xyxy.cpu().numpy().astype(int):
                out.append([int(b[0]), int(b[1]) + y1, int(b[2]), int(b[3]) + y1])
        return out

    def craft_boxes(self, bgr):
        self.load_craft()
        h, w = bgr.shape[:2]
        rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
        lines = []
        for y1, y2 in make_tiles(h, w):
            hl, fl = self.craft.detect(rgb[y1:y2], min_size=10, text_threshold=0.6, low_text=0.3, link_threshold=0.3,
                                       canvas_size=2560, mag_ratio=1.0, add_margin=0.05)
            for b in hl:
                lines.append([int(b[0]), int(b[2]) + y1, int(b[1]), int(b[3]) + y1])
            for poly in fl:
                xs, ys = [p[0] for p in poly], [p[1] for p in poly]
                lines.append([int(min(xs)), int(min(ys)) + y1, int(max(xs)), int(max(ys)) + y1])
        return [b for b in lines if b[2] - b[0] >= 6 and b[3] - b[1] >= 6]

    def rfdetr_boxes(self, bgr):
        self.load_rfdetr()
        h, w = bgr.shape[:2]
        out = []
        try:
            import torch
        except Exception:  # noqa
            torch = None
        for y1, y2 in make_tiles(h, w):
            tile = bgr[y1:y2]
            rgb = cv2.cvtColor(tile, cv2.COLOR_BGR2RGB)
            image = Image.fromarray(rgb)
            try:
                detections = self.rf_predictor.predict(image, threshold=self.RFDETR_THRESHOLD)
            except Exception as e:  # noqa
                is_cuda_oom = bool(torch is not None and self.cuda and (
                    isinstance(e, getattr(torch.cuda, "OutOfMemoryError", ())) or "out of memory" in str(e).lower()
                ))
                if is_cuda_oom:
                    try:
                        torch.cuda.empty_cache()
                    except Exception:  # noqa
                        pass
                    raise RuntimeError("RF-DETR hết VRAM khi xử lý trang này. Hãy giảm tác vụ đang chạy hoặc chuyển sang YOLO + CRAFT.") from e
                raise RuntimeError("RF-DETR không xử lý được ảnh: %s" % e) from e

            boxes = getattr(detections, "xyxy", None)
            if boxes is None:
                continue
            boxes = np.asarray(boxes)
            class_ids = getattr(detections, "class_id", None)
            class_ids = np.asarray(class_ids) if class_ids is not None else None
            data = getattr(detections, "data", {}) or {}
            class_names = data.get("class_name") if hasattr(data, "get") else None
            class_names = np.asarray(class_names) if class_names is not None else None
            masks = getattr(detections, "mask", None)
            masks = np.asarray(masks) if masks is not None else None

            for i, raw_box in enumerate(boxes):
                allowed = False
                label = ""
                if class_names is not None and i < len(class_names):
                    label = str(class_names[i]).strip().lower().replace(" ", "_")
                if label in ("speech_bubble", "narration_block", "sfx_text"):
                    allowed = True
                elif label == "frame":
                    allowed = False
                elif class_ids is not None and i < len(class_ids):
                    try:
                        allowed = int(class_ids[i]) in self.RFDETR_CLASSES
                    except (TypeError, ValueError):
                        allowed = False
                if not allowed:
                    continue

                # Dung instance mask de lay extent sat doi tuong; neu thieu mask thi dung bbox cua model.
                coords = None
                if masks is not None and i < len(masks):
                    mask = np.asarray(masks[i]).astype(bool)
                    if mask.ndim == 2 and mask.size:
                        if mask.shape != tile.shape[:2]:
                            mask = cv2.resize(mask.astype(np.uint8), (tile.shape[1], tile.shape[0]),
                                              interpolation=cv2.INTER_NEAREST).astype(bool)
                        my, mx = np.where(mask)
                        if mx.size and my.size:
                            coords = [int(mx.min()), int(my.min()), int(mx.max()) + 1, int(my.max()) + 1]
                if coords is None:
                    coords = [int(round(v)) for v in raw_box[:4]]

                x1, ty1, x2, ty2 = coords
                if x2 - x1 >= 6 and ty2 - ty1 >= 6:
                    out.append([x1, ty1 + y1, x2, ty2 + y1])
        return out

    def detect(self, bgr):
        h, w = bgr.shape[:2]
        if self.mode == "rfdetr":
            boxes = self.rfdetr_boxes(bgr)
        else:
            boxes, err = [], None
            try:
                boxes = self.yolo_boxes(bgr)
            except Exception as e:  # noqa
                err = e
            try:
                for b in group_lines(self.craft_boxes(bgr)):
                    area = max(1, (b[2] - b[0]) * (b[3] - b[1]))
                    if max([box_inter(b, o) for o in boxes] or [0]) < 0.5 * area:
                        boxes.append(b)
            except Exception as e:  # noqa
                if not boxes:
                    raise RuntimeError("YOLO và CRAFT đều không chạy được: %s / %s" % (err, e))
                SAY("CRAFT gặp lỗi, tiếp tục với kết quả YOLO: %s" % e)
            if not boxes and err is not None:
                raise RuntimeError("YOLO + CRAFT không tìm được vùng chữ. YOLO: %s" % err)
        out = []
        for b in boxes:
            x1, y1, x2, y2 = max(0, b[0]), max(0, b[1]), min(w, b[2]), min(h, b[3])
            if x2 - x1 > 8 and y2 - y1 > 8:
                out.append([int(x1), int(y1), int(x2), int(y2)])
        return merge_boxes(out, h, w)


def merge_boxes(boxes, h, w):
    """Gop cac box chong len nhau nhieu, sap xep theo thu tu doc (tren->duoi, phai->trai)."""
    out = []
    for b in sorted(boxes, key=lambda b: -(b[2] - b[0]) * (b[3] - b[1])):
        for o in out:
            ix = max(0, min(b[2], o[2]) - max(b[0], o[0]))
            iy = max(0, min(b[3], o[3]) - max(b[1], o[1]))
            if ix * iy > 0.6 * (b[2] - b[0]) * (b[3] - b[1]):
                o[0], o[1], o[2], o[3] = min(o[0], b[0]), min(o[1], b[1]), max(o[2], b[2]), max(o[3], b[3])
                break
        else:
            out.append(list(b))
    return sort_reading(out, h)


def sort_reading(boxes, h):
    return sorted(boxes, key=lambda b: (round(((b[1] + b[3]) / 2) / max(1, h / 8)), -((b[0] + b[2]) / 2)))



# ------------------------------------------------------------------ llama.cpp (GGUF, GPU)
def free_port():
    with socket.socket() as k:
        k.bind(("127.0.0.1", 0))
        return k.getsockname()[1]


def choose_assets(assets, backend):
    """Chon file zip llama.cpp cho Windows: vulkan (moi GPU) hoac cuda (NVIDIA)."""
    names = [a for a in assets if a["name"].endswith(".zip") and "win" in a["name"] and "x64" in a["name"]
             and not a["name"].startswith("cudart")]
    key = "vulkan" if backend == "vulkan" else "cuda"
    main = [a for a in names if key in a["name"]]
    if backend == "cuda":
        main.sort(key=lambda a: ("cuda-12" not in a["name"], a["name"]))
    if not main:
        return []
    todo = [main[0]]
    if backend == "cuda":
        m = re.search(r"cuda-([\d.]+)", main[0]["name"])
        rt = [a for a in assets if a["name"].startswith("cudart") and m and ("cuda-" + m.group(1)) in a["name"]]
        todo += rt[:1]
    return todo


PINNED_TAG = "b10082"  # ban da biet co file Windows, dung khi khong tra cuu duoc


def fetch_release(backend="vulkan"):
    """Tim ban build llama.cpp (the bNNNN) moi nhat co file Windows. Bo qua cac the phien ban kieu v1.1.1 (khong co file)."""
    ua = {"User-Agent": "Mozilla/5.0 MangaTrans"}

    def get(u):
        with urllib.request.urlopen(urllib.request.Request(u, headers=ua), timeout=30) as r:
            return r.read().decode("utf-8", "replace")
    nums = []
    try:  # trang web (khong bi rate limit nhu API)
        nums = sorted({int(x) for x in re.findall(r"/releases/tag/b(\d+)", get("https://github.com/ggml-org/llama.cpp/releases"))}, reverse=True)
    except Exception:  # noqa
        pass
    if not nums:
        try:  # du phong: API
            rels = json.loads(get("https://api.github.com/repos/ggml-org/llama.cpp/releases?per_page=15"))
            nums = sorted({int(r["tag_name"][1:]) for r in rels if re.match(r"^b\d+$", r.get("tag_name", ""))}, reverse=True)
        except Exception:  # noqa
            pass
    for n in nums[:8]:  # ban moi nhat co the chua kip dua file len -> thu lui lai
        tag = "b%d" % n
        try:
            page = get("https://github.com/ggml-org/llama.cpp/releases/expanded_assets/" + tag)
        except Exception:  # noqa
            continue
        hrefs = re.findall(r'href="(/ggml-org/llama\.cpp/releases/download/[^"]+)"', page)
        assets = [{"name": urllib.parse.unquote(h.rsplit("/", 1)[1]), "browser_download_url": "https://github.com" + h} for h in hrefs]
        if choose_assets(assets, backend):
            return tag, assets
    tag, base = PINNED_TAG, "https://github.com/ggml-org/llama.cpp/releases/download/%s/" % PINNED_TAG
    names = ["llama-%s-bin-win-vulkan-x64.zip" % tag, "llama-%s-bin-win-cuda-12.4-x64.zip" % tag, "cudart-llama-bin-win-cuda-12.4-x64.zip"]
    return tag, [{"name": n, "browser_download_url": base + n} for n in names]


def download_llama(backend, say):
    tag, assets = fetch_release(backend)
    todo = choose_assets(assets, backend)
    if not todo:
        raise RuntimeError("Không tìm thấy bản llama.cpp %s cho Windows trong release %s" % (backend, tag))
    dest = os.path.join(HERE, "llama", backend)
    os.makedirs(dest, exist_ok=True)
    for a in todo:
        zp = os.path.join(dest, a["name"])
        with urllib.request.urlopen(urllib.request.Request(a["browser_download_url"], headers={"User-Agent": "MangaTrans"}), timeout=60) as r, open(zp, "wb") as f:
            total, got, last = int(r.headers.get("Content-Length") or 0), 0, 0
            while True:
                b = r.read(1 << 20)
                if not b:
                    break
                f.write(b)
                got += len(b)
                if time.time() - last > 0.5:
                    last = time.time()
                    say("Đang tải %s… %d%%" % (a["name"], got * 100 // total if total else 0))
        say("Đang giải nén %s…" % a["name"])
        with zipfile.ZipFile(zp) as z:
            z.extractall(dest)
        os.remove(zp)
    return tag


class Llama:
    """Quan ly llama-server (llama.cpp) chay file GGUF tren GPU. Moi 'role' (tr / ocr) mot tien trinh."""

    def __init__(self):
        self.procs = {}
        self.dl_lock = threading.Lock()
        atexit.register(self.stop_all)

    def exe(self, cfg):
        g = cfg.get("gguf", {})
        p = (g.get("exe") or "").strip()
        if p and os.path.exists(p):
            return p
        for base in (os.path.join(HERE, "llama", g.get("backend", "vulkan")), os.path.join(HERE, "llama")):
            for root, _, files in os.walk(base):
                for f in files:
                    if f.lower() in ("llama-server.exe", "llama-server"):
                        return os.path.join(root, f)
        return shutil.which("llama-server")

    def tail(self, path, n=700):
        try:
            return open(path, encoding="utf-8", errors="replace").read()[-n:]
        except Exception:  # noqa
            return ""

    def ensure(self, role, cfg, model, mmproj="", say=print):
        g = cfg["gguf"]
        ocr_preset = cfg.get("ocr", {}).get("gguf_preset", "") if role == "ocr" else ""
        is_glm_ocr = ocr_preset == OCR_GLM_PRESET
        key = (model, mmproj, int(g["ngl"]), int(g["ctx"]), g.get("exe", ""), ocr_preset)
        cur = self.procs.get(role)
        if cur and cur["key"] == key and cur["proc"].poll() is None:
            return cur["url"]
        self.stop(role)
        if not model or not os.path.exists(model):
            raise RuntimeError("Chưa chọn file GGUF hợp lệ trong Cài đặt")
        exe = self.exe(cfg)
        if not exe:  # lan dau: tu tai llama.cpp, nguoi dung khong phai lam gi
            with self.dl_lock:
                exe = self.exe(cfg)
                if not exe:
                    bk = g.get("backend", "vulkan")
                    say("Lần đầu dùng GGUF: đang tự tải llama.cpp (%s), chỉ cần một lần…" % bk)
                    try:
                        download_llama(bk, say)
                    except Exception as e:  # noqa
                        raise RuntimeError("Không tự tải được llama.cpp (%s). Kiểm tra mạng, hoặc tải tay bản win-%s-x64 "
                                           "từ github.com/ggml-org/llama.cpp/releases rồi giải nén vào thư mục llama/%s" % (e, bk, bk))
                    exe = self.exe(cfg)
                    if not exe:
                        raise RuntimeError("Đã tải llama.cpp nhưng không thấy llama-server.exe trong thư mục llama/")
        port, logp = free_port(), os.path.join(HERE, "llama_%s.log" % role)
        cmd = [exe, "-m", model, "--host", "127.0.0.1", "--port", str(port), "-ngl", str(g["ngl"]), "-c", str(g["ctx"])]
        if mmproj:
            cmd += ["--mmproj", mmproj]
        if is_glm_ocr:
            # GLM-OCR hien can tat flash attention va fit de tranh loi backend llama.cpp.
            cmd += ["--flash-attn", "off", "-fit", "off"]
        lf = open(logp, "w", encoding="utf-8", errors="replace")
        try:
            proc = subprocess.Popen(cmd, stdout=lf, stderr=subprocess.STDOUT, cwd=os.path.dirname(exe),
                                    creationflags=0x08000000 if os.name == "nt" else 0)
        except Exception:
            lf.close()
            raise
        base = "http://127.0.0.1:%d" % port
        # Dang ky PID va handle ngay sau Popen, khong doi model nap xong moi quan ly.
        # Nho vay app co the stop dung process neu model loi hoac dang khoi dong.
        self.procs[role] = {"proc": proc, "key": key, "url": base + "/v1", "log": logp, "log_file": lf}
        say("Đang nạp model %s vào GPU (lần đầu có thể mất vài chục giây)…" % os.path.basename(model))
        t0 = time.time()
        while True:
            if proc.poll() is not None:
                detail = self.tail(logp)
                self.stop(role)
                raise RuntimeError("llama-server thoát sớm: " + detail)
            try:
                with urllib.request.urlopen(base + "/health", timeout=3) as r:
                    if r.status == 200:
                        break
            except Exception:  # noqa
                pass
            if time.time() - t0 > 900:
                detail = self.tail(logp)
                self.stop(role)
                raise RuntimeError("Nạp model quá lâu: " + detail)
            time.sleep(1)
        return base + "/v1"

    def is_running(self, role):
        cur = self.procs.get(role)
        return bool(cur and cur.get("proc") and cur["proc"].poll() is None)

    def stop(self, role):
        """Dung dung llama-server cua role va thu hoi process/log handle truoc khi tra ve."""
        cur = self.procs.get(role)
        if not cur:
            return False
        proc = cur.get("proc")
        if proc is not None:
            try:
                if proc.poll() is None:
                    if os.name == "nt":
                        # Windows: kill ca process tree, tranh de lai tien trinh con chiem VRAM.
                        try:
                            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                           timeout=10, creationflags=0x08000000)
                        except Exception:  # noqa
                            pass
                    if proc.poll() is None:
                        proc.terminate()
                    try:
                        proc.wait(timeout=8)
                    except Exception:  # noqa
                        if proc.poll() is None:
                            proc.kill()
                        try:
                            proc.wait(timeout=5)
                        except Exception as e:  # noqa
                            raise RuntimeError("Không thể thu hồi llama-server (%s)." % proc.pid) from e
            except ProcessLookupError:  # process da tu thoat
                pass
            except OSError:
                if proc.poll() is None:
                    raise
            if proc.poll() is None:
                raise RuntimeError("llama-server (%s) vẫn còn chạy sau khi yêu cầu dừng." % proc.pid)
            # wait() thu hoi exit status cua child process truoc khi bo khoi registry.
            try:
                proc.wait(timeout=1)
            except Exception:  # noqa
                pass
        self.procs.pop(role, None)
        log_file = cur.get("log_file")
        if log_file:
            try:
                log_file.close()
            except Exception:  # noqa
                pass
        return True

    def stop_all(self):
        errors = []
        for r in list(self.procs):
            try:
                self.stop(r)
            except Exception as e:  # noqa
                errors.append("%s: %s" % (r, e))
        # Atexit khong nen nem them exception khi app dang dong; tra loi de caller co the log neu can.
        return errors

    def gpu_report(self, role):
        cur = self.procs.get(role)
        txt = self.tail(cur["log"], 20000) if cur else ""
        if not txt:
            return "Chưa có log (model chưa được nạp)."
        keep = [ln.strip() for ln in txt.splitlines() if re.search(
            r"ggml_cuda_init: found|ggml_vulkan: \d+ = |Vulkan\d+ \(|using device|offloaded \d+/\d+", ln)][:6]
        m = re.search(r"offloaded (\d+)/(\d+) layers to GPU", txt)
        ok = bool(m and int(m.group(1)) > 0)
        head = "GPU: ĐANG DÙNG (%s/%s lớp trên GPU)" % (m.group(1), m.group(2)) if ok else \
            "CẢNH BÁO: có vẻ đang chạy bằng CPU. Hãy tải llama.cpp bản Vulkan hoặc CUDA."
        return head + "\n" + "\n".join(keep)


LLAMA = Llama()


def pick_file(kind):
    import tkinter as tk
    from tkinter import filedialog
    ft = {"gguf": [("GGUF", "*.gguf")], "exe": [("llama-server", "*.exe")], "font": [("Font", "*.ttf *.otf")],
          "pt": [("Model .pt", "*.pt")], "onnx": [("Model ONNX", "*.onnx")]}.get(kind, [])
    root = tk.Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    try:
        if kind == "dir":
            return filedialog.askdirectory(title="Chọn thư mục truyện")
        return filedialog.askopenfilename(filetypes=ft + [("Tất cả", "*.*")])
    finally:
        root.destroy()


# ------------------------------------------------------------------ OCR engines
EN_ALLOW = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789 .,!?'’\"“”-–—:;…()&%$#@*+~"


PRE_I = {"AND", "BUT", "SO", "IF", "THAT", "WHEN", "WHAT", "AS", "THEN", "BECAUSE", "WHILE", "THOUGH", "OR", "WHERE", "WHY", "HOW", "WHO",
         "SINCE", "UNTIL", "BEFORE", "AFTER", "WELL", "OH", "YES", "NO", "HEY", "SORRY", "THINK", "KNOW", "GUESS", "HOPE", "WISH", "SAID"}


def fix_en(t):
    """Sua loi OCR hay gap voi chu truyen tranh tieng Anh: I bi doc thanh 1 / | l, ?! bi doc sai, '- ' do xuong dong."""
    if not t:
        return t
    letters = [c for c in t if c.isalpha()]
    caps = len(letters) >= 3 and sum(c.isupper() for c in letters) >= 0.7 * len(letters)
    toks = t.split()
    out = []
    for i, w in enumerate(toks):
        lead = re.match(r"^[\"'“‘(\[]*", w).group()
        trail = re.search(r"[\"'”’)\].,!?:;…]*$", w[len(lead):]).group()
        core = w[len(lead):len(w) - len(trail)] if trail else w[len(lead):]
        near = [x for x in (toks[i - 1] if i else "", toks[i + 1] if i + 1 < len(toks) else "") if re.search(r"[A-Za-z]{2,}", x)]
        if core in ("1", "|", "/", "\\", "l", "I", "¦", "[", "]", "!", "i") and near and (caps or core in ("1", "|", "l", "I", "¦")) \
                and not (core == "1" and not (i + 1 < len(toks) and re.search(r"[A-Za-z]", toks[i + 1]) and
                                              (i == 0 or re.search(r"[.!?,:;…]$", toks[i - 1]) or toks[i - 1].upper() in PRE_I))) \
                and not (core in ("/", "\\") and (toks[i - 1:i] + toks[i + 1:i + 2] and
                                                   {x.upper() for x in toks[i - 1:i] + toks[i + 1:i + 2]} & {"OR", "AND"})):
            core = "I"
        elif re.fullmatch(r"[1|/l]'(?:[Mm]|[Ll][Ll]|[Dd]|[Vv][Ee])", core):
            core = "I" + core[1:]
        elif caps and re.fullmatch(r"[1|/l][A-Z][A-Z']*", core) and core[1:] not in ("ST", "ND", "RD", "TH"):
            core = "I" + core[1:]
        elif caps and len(core) > 2:
            core = re.sub(r"(?<=[A-Z])[1|l](?=[A-Z])", "I", core)
            core = re.sub(r"(?<=[A-Z])0(?=[A-Z])|(?<=[A-Z]{3})0$", "O", core)
        out.append(lead + core + trail)
    r = " ".join(out)
    r = re.sub(r"([?!])[1|l](?=\s|$)", r"\1!", r)                       # ?1 -> ?!   !1 -> !!
    r = re.sub(r"(?<=[A-Za-z])\s?[:;]\s?7$", "?", r)                      # "DESIGNED: 7" -> "DESIGNED?"
    r = re.sub(r"(?<=[A-Z]{2})[1|]$", "!", r) if caps else r              # "WAIT1" -> "WAIT!"
    r = re.sub(r"(?:\.\s){2,}\.", "...", r)
    r = re.sub(r"(\w)- (?=\w)", r"\1-", r)                               # "WELL- DESIGNED" -> "WELL-DESIGNED"
    return r.strip()


class OCR:
    """engine: auto | manga-ocr | easyocr | vlm (model vision local qua Ollama/LM Studio)."""

    def __init__(self, c, cfg=None, say=print):
        self.c, self.cfg, self.say, self.mocr, self.easy = c, cfg, say, None, {}

    def manga(self, pil):
        if self.mocr is None:
            from manga_ocr import MangaOcr
            m = (self.c.get("manga_model") or "").strip()
            cpu = not use_cuda(self.cfg)
            self.say("manga-ocr: chạy bằng %s" % ("CPU" if cpu else "GPU (CUDA)"))
            self.mocr = MangaOcr(m, force_cpu=cpu) if m else MangaOcr(force_cpu=cpu)
        return self.mocr(pil).strip()

    def reader(self, code):
        if code not in self.easy:
            import easyocr
            gpu = use_cuda(self.cfg)
            self.say("EasyOCR (%s): chạy bằng %s" % (code, "GPU (CUDA)" if gpu else "CPU"))
            self.easy[code] = easyocr.Reader([code] if code == "en" else [code, "en"], gpu=gpu)
        return self.easy[code]

    # ---- EasyOCR: sua loi mat chu nho (vd. "I access" chi ra "access")
    # Nguyen nhan: min_size mac dinh 20px loai bo cac box nho (chu "I", dau cau), paragraph=True lai gop/bo sot,
    # va anh crop nho khong duoc phong to.
    EASY_PASSES = (
        dict(min_size=2, text_threshold=0.5, low_text=0.3, link_threshold=0.4, width_ths=0.8, mag_ratio=1.5, add_margin=0.1),
        dict(min_size=2, text_threshold=0.4, low_text=0.2, link_threshold=0.5, width_ths=1.0, mag_ratio=2.5, add_margin=0.15,
             contrast_ths=0.2, adjust_contrast=0.7),
    )

    @staticmethod
    def easy_prep(pil):
        """Phong to anh nho + them vien cung mau nen de chu sat mep khong bi cat."""
        img = pil.convert("RGB")
        w, h = img.size
        k = max(1.0, min(3.0, 800.0 / max(w, h)), min(4.0, 64.0 / max(1, min(w, h))))
        if k > 1.01:
            img = img.resize((int(w * k), int(h * k)), Image.LANCZOS)
        arr = np.array(img)
        edge = np.concatenate([arr[0], arr[-1], arr[:, 0], arr[:, -1]])
        fill = tuple(int(v) for v in np.median(edge, axis=0))
        pad = 16
        out = np.empty((arr.shape[0] + 2 * pad, arr.shape[1] + 2 * pad, 3), np.uint8)
        out[:] = fill
        out[pad:pad + arr.shape[0], pad:pad + arr.shape[1]] = arr
        return out

    @staticmethod
    def easy_join(items):
        """Ghep cac box thanh text theo thu tu doc: nhom theo dong (trai->phai), cac dong tu tren xuong."""
        its = []
        for box, txt, conf in items:
            txt = (txt or "").strip()
            if not txt:
                continue
            ys = [p[1] for p in box]
            xs = [p[0] for p in box]
            its.append(dict(t=txt, c=float(conf), x=(min(xs) + max(xs)) / 2, y=(min(ys) + max(ys)) / 2, h=max(1.0, max(ys) - min(ys))))
        if not its:
            return ""
        its.sort(key=lambda d: d["y"])
        med_h = sorted(d["h"] for d in its)[len(its) // 2]
        lines = []
        for d in its:
            for ln in lines:
                if abs(ln["y"] - d["y"]) < 0.6 * max(med_h, d["h"]):
                    ln["items"].append(d)
                    ln["y"] = sum(i["y"] for i in ln["items"]) / len(ln["items"])
                    break
            else:
                lines.append(dict(y=d["y"], items=[d]))
        lines.sort(key=lambda ln: ln["y"])
        return " ".join(" ".join(i["t"] for i in sorted(ln["items"], key=lambda i: i["x"])) for ln in lines)

    def easy_text(self, code, pil):
        """Chay 2 luot EasyOCR (tham so khac nhau), giu ket qua day du nhat. Tra ve (text, do_tin_cay_tb, so_ky_tu)."""
        arr = self.easy_prep(pil)
        rd = self.reader(code)
        best = ("", 0.0, 0, -1.0)
        for kw in self.EASY_PASSES:
            if code == "en":  # khong cho nhan ra / | \\ ... : tranh chu "I" bi doc thanh "/" "|" "1"
                kw = dict(kw, allowlist=EN_ALLOW)
            try:
                res = rd.readtext(arr, detail=1, paragraph=False, **kw)
            except Exception:  # noqa
                continue
            txt = self.easy_join(res)
            n = sum(len(r[1].strip()) for r in res)
            conf = sum(r[2] * len(r[1].strip()) for r in res) / max(1, n)
            score = sum(r[2] * len(r[1].strip()) for r in res)
            if score > best[3]:
                best = (txt, conf, n, score)
        return best[0].strip(), best[1], best[2]

    def easyread(self, code, pil):
        return self.easy_text(code, pil)[0]

    def easy_best(self, pil):
        best = ("", "en", -1.0)
        for lang, code in (("ko", "ko"), ("ja", "ja"), ("zh", "ch_sim"), ("en", "en")):
            txt, conf, n = self.easy_text(code, pil)
            if not txt:
                continue
            score = conf * min(1.0, n / 4.0)
            if score > best[2]:
                best = (txt, lang, score)
        return best[0].strip(), best[1]

    def vlm(self, pil):
        if max(pil.size) < 200:  # model thi giac doc tot hon khi anh du lon
            k = min(4.0, 200.0 / max(pil.size))
            pil = pil.resize((int(pil.width * k), int(pil.height * k)), Image.LANCZOS)
        buf = io.BytesIO()
        pil.convert("RGB").save(buf, "PNG")
        img = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()
        preset = self.c.get("gguf_preset", "") if self.c.get("engine") == "gguf" else ""
        is_glm_ocr = preset == OCR_GLM_PRESET
        c = dict(self.c, temperature=0.02 if is_glm_ocr else 0, max_tokens=400)
        if c.get("engine") == "gguf":
            c.update(endpoint=LLAMA.ensure("ocr", self.cfg, c["gguf_path"], c.get("gguf_mmproj", ""), self.say), model="gguf", key="")
        custom_prompt = (self.c.get("prompt") or "").strip()
        prompt = custom_prompt or ("OCR" if is_glm_ocr else OCR_PROMPT)
        t = chat_completion(c, [{"role": "user", "content": [
            {"type": "text", "text": prompt}, {"type": "image_url", "image_url": {"url": img}}]}])
        t = re.sub(r"\s*\n\s*", " ", t.strip().strip("`").strip())
        t = re.sub(r"^(?:ocr|text|transcription)\s*:\s*", "", t, flags=re.I).strip(" \"'“”")
        return "" if re.match(r"(?:no (?:readable )?text|there is no|none\b|n/a)", t, re.I) else t

    def guess(self, pil):
        t_en, conf, _ = self.easy_text("en", pil)  # thu tieng Anh truoc: nhanh, va tranh manga-ocr doc nham chu Latin thanh kana
        letters = sum(c.isascii() and c.isalpha() for c in t_en)
        if letters >= 2 and conf >= 0.5 and letters >= 0.6 * max(1, len(t_en.replace(" ", ""))):
            return t_en, "en"
        t = self.easyread("ko", pil)
        if script_counts(t)[1] >= 1:
            return t, "ko"
        t = self.manga(pil)
        if script_counts(t)[0] >= 1:
            return t, "ja"
        t2 = self.easyread("ch_sim", pil)
        if script_counts(t2)[2] >= 1:
            return t2, "zh"
        return (t_en or self.easyread("en", pil)), "en"

    def read(self, pil, lang):
        t, lg = self._read(pil, lang)
        return (fix_en(t) if lg == "en" else t), lg

    def _read(self, pil, lang):
        """Tra ve (text, lang). lang None/'auto' = tu nhan dien."""
        auto = lang in (None, "auto")
        e = self.c.get("engine", "auto")
        if e in ("vlm", "gguf"):
            t = self.vlm(pil)
            return t, (lang_of_text(t) if auto else lang)
        if e == "manga-ocr":
            return self.manga(pil), "ja"
        if e == "easyocr":
            if auto:
                return self.easy_best(pil)
            return self.easyread({"zh": "ch_sim"}.get(lang, lang), pil), lang
        if auto:
            return self.guess(pil)
        return (self.manga(pil) if lang == "ja" else self.easyread({"zh": "ch_sim"}.get(lang, lang), pil)), lang


# ------------------------------------------------------------------ Local translators
class LLMTranslator:
    """Dich bang LLM local (Ollama / LM Studio / llama.cpp...) - tu chon model."""

    def __init__(self, c, opts=None):
        self.c = c
        self.opts = c if opts is None else opts  # vision / reasoning / instructions
        self.can_vision = True
        self._novision = False
        self._imgc = (None, "")

    def _page_image(self, page):
        """Anh ca trang (JPEG, toi da 1280px) de gui kem cho LLM lam ngu canh (che do Vision)."""
        if page is None or not self.opts.get("vision") or not self.can_vision or self._novision:
            return ""
        if self._imgc[0] == id(page) and self._imgc[1]:
            return self._imgc[1]
        try:
            img = page.bgr
            h, w = img.shape[:2]
            sc = 1280.0 / max(h, w)
            if sc < 1:
                img = cv2.resize(img, (max(1, int(w * sc)), max(1, int(h * sc))), interpolation=cv2.INTER_AREA)
            ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 80])
            url = "data:image/jpeg;base64," + base64.b64encode(buf.tobytes()).decode("ascii") if ok else ""
        except Exception:  # noqa
            url = ""
        self._imgc = (id(page), url)
        return url

    def _lines(self, texts, tl, page=None):
        o = self.opts
        sysmsg = ("You are a professional manga and comic translator. Translate every numbered line into %s. "
                  "Use natural, concise dialogue that fits a speech bubble. Reply with ONLY the translations, one per line, "
                  "keeping the same numbering like '1. ...'. No notes, no explanations." % LANGNAME.get(tl, tl))
        extra = str(o.get("instructions") or "").strip()
        if extra:
            sysmsg += "\n\nAdditional instructions from the user (follow them exactly; they take priority for names, spelling and tone):\n" + extra
        user = "\n".join("%d. %s" % (i + 1, t) for i, t in enumerate(texts))
        c = dict(self.c)
        c["reasoning"] = o.get("reasoning") or "default"
        img = self._page_image(page)
        if img:
            msgs = [{"role": "system", "content": sysmsg + "\n\nThe full manga page image is attached only as visual context "
                                                      "(who is speaking, the scene, the tone). Translate ONLY the numbered lines."},
                    {"role": "user", "content": [{"type": "text", "text": user}, {"type": "image_url", "image_url": {"url": img}}]}]
            try:
                out = chat_completion(c, msgs)
            except RuntimeError:  # model khong ho tro anh -> dich lai bang chu, khong thu lai voi anh nua
                self._novision = True
                img = ""
        if not img:
            out = chat_completion(c, [{"role": "system", "content": sysmsg}, {"role": "user", "content": user}])
        got, last = {}, None
        for ln in out.splitlines():
            m = re.match(r"^\s*(\d+)\s*[\.\)\:\uff1a\-]\s*(.*)$", ln)
            if m:
                last = int(m.group(1))
                got[last] = m.group(2).strip()
            elif ln.strip() and last is not None:
                got[last] += " " + ln.strip()
        return got

    def translate_many(self, texts, tl="vi", sl="auto", page=None):
        clean = [" ".join(t.split()) for t in texts]
        idx = [i for i, t in enumerate(clean) if t]
        res = [""] * len(clean)
        if not idx:
            return res
        got = self._lines([clean[i] for i in idx], tl, page)
        for n, i in enumerate(idx, 1):
            if got.get(n):
                res[i] = got[n]
            else:  # thieu dong -> dich rieng
                res[i] = self._lines([clean[i]], tl, page).get(1, "")
        return res

    def translate(self, text, tl="vi", sl="auto"):
        return self.translate_many([text], tl, sl)[0]


class GGUFTranslator(LLMTranslator):
    """Dich bang file GGUF chon tay, chay tren GPU qua llama-server (llama.cpp)."""

    def __init__(self, cfg, say=print):
        super().__init__({"endpoint": "", "model": "gguf", "key": ""}, cfg["tr"])
        self.cfg, self.say = cfg, say

    def translate_many(self, texts, tl="vi", sl="auto", page=None):
        mm = str(self.cfg["tr"].get("gguf_mmproj") or "").strip()
        self.can_vision = bool(mm)  # Vision voi GGUF can file mmproj di kem
        self.c["endpoint"] = LLAMA.ensure("tr", self.cfg, self.cfg["tr"]["gguf_path"], mm, self.say)
        return super().translate_many(texts, tl, sl, page)

    def report(self):
        return LLAMA.gpu_report("tr")


class HFTranslator:
    """Dich offline bang model seq2seq tren HuggingFace (NLLB, M2M100, opus-mt...) - go ten model bat ky."""

    def __init__(self, model_id):
        self.id, self.tok, self.m = model_id.strip(), None, None

    def load(self):
        if self.m is None:
            from transformers import AutoTokenizer, AutoModelForSeq2SeqLM
            import torch
            self.dev = "cuda" if torch.cuda.is_available() else "cpu"
            self.tok = AutoTokenizer.from_pretrained(self.id)
            self.m = AutoModelForSeq2SeqLM.from_pretrained(self.id).to(self.dev).eval()

    def unload(self):
        """Giai phong model HuggingFace khoi VRAM khi engine duoc chuyen sang provider khac."""
        self.m = None
        self.tok = None
        try:
            import gc
            gc.collect()
            import torch
            if torch.cuda.is_available():
                torch.cuda.empty_cache()
        except Exception:  # noqa
            pass

    def translate_many(self, texts, tl="vi", sl="auto", page=None):
        self.load()
        import torch
        clean = [" ".join(t.split()) for t in texts]
        res = [""] * len(clean)
        groups = {}
        for i, t in enumerate(clean):
            if t:
                groups.setdefault(sl if sl != "auto" else lang_of_text(t), []).append(i)
        low = self.id.lower()
        for lang, ids in groups.items():
            kw = {}
            if "nllb" in low:
                self.tok.src_lang = NLLB.get(lang, "eng_Latn")
                kw["forced_bos_token_id"] = self.tok.convert_tokens_to_ids(NLLB.get(tl, "vie_Latn"))
            elif "m2m" in low:
                self.tok.src_lang = lang
                kw["forced_bos_token_id"] = self.tok.get_lang_id(tl)
            for b in range(0, len(ids), 8):
                part = ids[b:b + 8]
                enc = self.tok([clean[i] for i in part], return_tensors="pt", padding=True, truncation=True, max_length=256).to(self.dev)
                with torch.no_grad():
                    out = self.m.generate(**enc, num_beams=4, max_new_tokens=256, **kw)
                for i, o in zip(part, self.tok.batch_decode(out, skip_special_tokens=True)):
                    res[i] = o.strip()
        return res

    def translate(self, text, tl="vi", sl="auto"):
        return self.translate_many([text], tl, sl)[0]


# ------------------------------------------------------------------ Clean + typeset
# ---------------------------------------------------------------------------------------------
# Xoa chu bang model inpainting (LaMa danh rieng cho manga/anime, TorchScript, chay GPU neu co)
# ---------------------------------------------------------------------------------------------
INP = {"engine": "auto", "model": "", "mask": "ai", "seg_model": "", "grow": 3}   # auto: nen dac -> to mau nen, nen phuc tap -> LaMa | lama: luon LaMa | opencv
SAY = lambda m: None                    # main.py gan ham bao tien do len thanh trang thai
LAMA_URL = "https://github.com/Sanster/models/releases/download/AnimeMangaInpainting/anime-manga-big-lama.pt"
LAMA_MIN_BYTES = 150 * 1024 * 1024


SEG_URL = "https://github.com/zyddnys/manga-image-translator/releases/download/beta-0.3/comictextdetector.pt.onnx"
SEG_MIN_BYTES = 60 * 1024 * 1024


class TextSeg:
    """Model comic-text-detector (ONNX, chay bang OpenCV DNN - khong can them thu vien) cho mat na tung net chu."""
    _net, _bad = None, False
    _lock = threading.Lock()

    @classmethod
    def path(cls):
        p = (INP.get("seg_model") or "").strip()
        return p if p else os.path.join(HERE, "models", "comictextdetector.pt.onnx")

    @classmethod
    def download(cls, say=None):
        say = say or SAY
        dest = cls.path()
        if (INP.get("seg_model") or "").strip():
            if not os.path.isfile(dest):
                raise RuntimeError("Không thấy file model nhận diện nét chữ: %s" % dest)
            return dest
        if os.path.isfile(dest) and os.path.getsize(dest) >= SEG_MIN_BYTES:
            return dest
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        part = dest + ".part"
        req = urllib.request.Request(SEG_URL, headers={"User-Agent": "MangaTrans"})
        with urllib.request.urlopen(req, timeout=60) as r, open(part, "wb") as f:
            total = int(r.headers.get("Content-Length") or 0)
            got, last = 0, 0
            while True:
                b = r.read(1 << 20)
                if not b:
                    break
                f.write(b)
                got += len(b)
                if got - last >= 8 << 20:
                    last = got
                    say("Đang tải model nhận diện nét chữ… %d/%d MB" % (got >> 20, total >> 20))
        if os.path.getsize(part) < SEG_MIN_BYTES:
            os.remove(part)
            raise RuntimeError("File model tải về bị thiếu, thử lại")
        os.replace(part, dest)
        say("Đã tải xong model nhận diện nét chữ.")
        return dest

    @classmethod
    def load(cls):
        with cls._lock:
            if cls._net is not None:
                return cls._net
            if cls._bad:
                return None
            try:
                p = cls.download()
                SAY("Đang nạp model nhận diện nét chữ…")
                cls._net = cv2.dnn.readNetFromONNX(p)
                return cls._net
            except Exception as e:  # noqa
                cls._bad = True
                SAY("Không dùng được model nhận diện nét chữ (%s) → dùng cách cổ điển." % str(e)[:140])
                return None

    @classmethod
    def _run(cls, img, net):
        h, w = img.shape[:2]
        S = 1024
        r = min(S / float(h), S / float(w))
        nh, nw = max(1, int(round(h * r))), max(1, int(round(w * r)))
        canvas = np.zeros((S, S, 3), np.uint8)
        canvas[:nh, :nw] = cv2.resize(img, (nw, nh), interpolation=cv2.INTER_AREA if r < 1 else cv2.INTER_LINEAR)
        net.setInput(cv2.dnn.blobFromImage(canvas, 1 / 255.0, (S, S), swapRB=True))
        outs = net.forward(net.getUnconnectedOutLayersNames())
        seg = None
        for o in outs:  # tim dau ra mat na: (1,1,S,S)
            if o.ndim == 4 and o.shape[1] == 1:
                seg = o[0, 0]
        if seg is None:
            raise RuntimeError("model không có đầu ra mặt nạ")
        return cv2.resize(seg[:nh, :nw], (w, h), interpolation=cv2.INTER_LINEAR)

    @classmethod
    def mask(cls, img):
        """Tra ve float32 HxW (0..1) hoac None. Trang dai (webtoon) duoc cat thanh nhieu manh de khong bi thu nho."""
        net = cls.load()
        if net is None:
            return None
        try:
            h, w = img.shape[:2]
            if h <= 1.7 * w:
                return cls._run(img, net).astype(np.float32)
            out = np.zeros((h, w), np.float32)
            step, ov = int(1.4 * w), int(0.15 * w)
            y = 0
            while y < h:
                y2 = min(h, y + step + ov)
                out[y:y2] = np.maximum(out[y:y2], cls._run(img[y:y2], net))
                if y2 >= h:
                    break
                y += step
            return out
        except Exception as e:  # noqa
            cls._bad = True
            SAY("Model nhận diện nét chữ lỗi (%s) → dùng cách cổ điển." % str(e)[:140])
            return None



class Lama:
    _model, _dev, _bad = None, "cpu", False
    _lock = threading.Lock()

    @classmethod
    def path(cls):
        p = (INP.get("model") or "").strip()
        return p if p else os.path.join(HERE, "models", "anime-manga-big-lama.pt")

    @classmethod
    def download(cls, say=None):
        say = say or SAY
        dest = cls.path()
        if (INP.get("model") or "").strip():  # nguoi dung tu tro file: dung luon, khong tu tai de
            if not os.path.isfile(dest):
                raise RuntimeError("Không thấy file model xoá chữ: %s" % dest)
            return dest
        if os.path.isfile(dest) and os.path.getsize(dest) >= LAMA_MIN_BYTES:
            return dest
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        part = dest + ".part"
        req = urllib.request.Request(LAMA_URL, headers={"User-Agent": "MangaTrans"})
        with urllib.request.urlopen(req, timeout=60) as r, open(part, "wb") as f:
            total = int(r.headers.get("Content-Length") or 0)
            got, last = 0, 0
            while True:
                b = r.read(1 << 20)
                if not b:
                    break
                f.write(b)
                got += len(b)
                if got - last >= 8 << 20:
                    last = got
                    say("Đang tải model xoá chữ LaMa (manga)… %d/%d MB" % (got >> 20, total >> 20))
        if os.path.getsize(part) < LAMA_MIN_BYTES:
            os.remove(part)
            raise RuntimeError("File model tải về bị thiếu, thử lại")
        os.replace(part, dest)
        say("Đã tải xong model xoá chữ LaMa.")
        return dest

    @classmethod
    def load(cls):
        """Tra ve model hoac None (neu loi se tu dung OpenCV, khong lam hong ca luot dich)."""
        with cls._lock:
            if cls._model is not None:
                return cls._model
            if cls._bad:
                return None
            try:
                p = cls.download()  # bao loi file/tai truoc khi nap torch
                import torch
                cls._dev = "cuda" if torch.cuda.is_available() else "cpu"
                SAY("Đang nạp model xoá chữ LaMa (%s)…" % cls._dev.upper())
                try:
                    cls._model = torch.jit.load(p, map_location=cls._dev).eval()
                except Exception as e:  # noqa
                    raise RuntimeError("file không phải model TorchScript (.pt dạng jit) nạp được: %s" % e)
                return cls._model
            except Exception as e:  # noqa
                cls._bad = True
                SAY("Không dùng được model LaMa (%s) → dùng OpenCV." % str(e)[:160])
                return None

    @classmethod
    def run(cls, bgr, mask):
        model = cls.load()
        if model is None:
            return None
        import torch
        h, w = bgr.shape[:2]
        sc = 1.0
        if max(h, w) > 1280:
            sc = 1280.0 / max(h, w)
            bgr = cv2.resize(bgr, (int(w * sc), int(h * sc)), interpolation=cv2.INTER_AREA)
            mask = cv2.resize(mask, (bgr.shape[1], bgr.shape[0]), interpolation=cv2.INTER_NEAREST)
        H, W = bgr.shape[:2]
        rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
        ph, pw = (-H) % 64, (-W) % 64
        rgb = np.pad(rgb, ((0, ph), (0, pw), (0, 0)), mode="symmetric")
        mk = np.pad((mask > 0).astype(np.float32), ((0, ph), (0, pw)), mode="symmetric")
        ti = torch.from_numpy(rgb.astype(np.float32) / 255.0).permute(2, 0, 1).unsqueeze(0).to(cls._dev)
        tm = torch.from_numpy(mk).unsqueeze(0).unsqueeze(0).to(cls._dev)
        with torch.no_grad():
            out = model(ti, tm)
        res = out[0].permute(1, 2, 0).float().cpu().numpy()
        res = np.clip(res * 255.0, 0, 255).astype(np.uint8)[:H, :W]
        res = cv2.cvtColor(res, cv2.COLOR_RGB2BGR)
        if sc != 1.0:
            res = cv2.resize(res, (w, h), interpolation=cv2.INTER_CUBIC)
        return res


def lama_inpaint(img, mask, boxes):
    """Xoa cac pixel trong mask (toan trang) bang LaMa, theo tung cua so quanh moi vung chu. Sua truc tiep img."""
    hh, ww = img.shape[:2]
    for (x1, y1, x2, y2) in boxes:
        if not mask[y1:y2, x1:x2].any():
            continue
        pad = max(48, int(0.6 * max(x2 - x1, y2 - y1)))
        cx1, cy1, cx2, cy2 = max(0, x1 - pad), max(0, y1 - pad), min(ww, x2 + pad), min(hh, y2 + pad)
        sub = img[cy1:cy2, cx1:cx2]
        m = mask[cy1:cy2, cx1:cx2]
        out = Lama.run(sub.copy(), m)
        if out is None:
            return False
        soft = cv2.dilate(m, np.ones((3, 3), np.uint8), iterations=1) > 0
        sub[soft] = out[soft]
        mask[cy1:cy2, cx1:cx2] = 0  # cac vung chu nam trong cua so nay da xoa luon
    return True



def clean_region(img, box, lama_mask=None, seg=None):
    """Xoa chu trong box. Mat na net chu: tu model AI (seg) neu co, neu khong thi Otsu.
    Nen phang -> to mau nen; nen sac do/hoa tiet -> OpenCV inpaint hoac LaMa. Tra ve (mau nen, nen_phuc_tap)."""
    x1, y1, x2, y2 = box
    H, W = img.shape[:2]
    roi = img[y1:y2, x1:x2]
    if roi.size == 0:
        return (255, 255, 255), False
    grow = INP.get("grow", 3)
    bw = None
    if seg is not None:
        e = 8  # chu co the long ra ngoai khung do detector khoanh thieu
        ex1, ey1, ex2, ey2 = max(0, x1 - e), max(0, y1 - e), min(W, x2 + e), min(H, y2 + e)
        sm = (seg[ey1:ey2, ex1:ex2] > 0.3).astype(np.uint8) * 255
        if (sm[(y1 - ey1):(y2 - ey1), (x1 - ex1):(x2 - ex1)] > 0).mean() >= 0.01:
            # bo cac cum qua nho (nhieu) va dilate cho phu vien chu
            n, lab, st, _ = cv2.connectedComponentsWithStats(sm, connectivity=8)
            for i in range(1, n):
                if st[i, cv2.CC_STAT_AREA] < 4:
                    sm[lab == i] = 0
            if grow > 0:
                sm = cv2.dilate(sm, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * grow + 1, 2 * grow + 1)))
            bw = np.zeros((H, W), np.uint8)
            bw[ey1:ey2, ex1:ex2] = sm
            box = (ex1, ey1, ex2, ey2)
            x1, y1, x2, y2 = box
            roi = img[y1:y2, x1:x2]
            bw = bw[y1:y2, x1:x2]
    if bw is None:
        gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)
        _, bw = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
        if (bw > 0).mean() > 0.5:
            bw = 255 - bw
        bw = cv2.dilate(bw, np.ones((3, 3), np.uint8), iterations=2)
    ring = cv2.dilate(bw, np.ones((9, 9), np.uint8)) - bw  # vanh nen sat nét chu
    bgpix = roi[ring > 0] if (ring > 0).sum() >= 20 else roi[bw == 0]
    if len(bgpix) == 0:
        return (255, 255, 255), False
    med = np.median(bgpix, axis=0)
    sd = float(bgpix.std(axis=0).mean())
    complex_bg = bool(sd >= 20)
    color = (int(med[2]), int(med[1]), int(med[0]))
    eng = INP["engine"]
    if eng == "lama" or (eng == "auto" and complex_bg):
        if lama_mask is not None:
            lama_mask[y1:y2, x1:x2][bw > 0] = 255
            return color, complex_bg
    if sd < 8:
        roi[bw > 0] = med.astype(np.uint8)
    else:
        img[y1:y2, x1:x2] = cv2.inpaint(roi, bw, 3, cv2.INPAINT_TELEA)
    return color, complex_bg


def wrap_text(draw, text, font, maxw):
    lines = []
    for para in text.split("\n"):
        cur = ""
        for word in para.split(" "):
            t = (cur + " " + word) if cur else word
            if draw.textlength(t, font=font) <= maxw:
                cur = t
                continue
            if cur:
                lines.append(cur)
            if draw.textlength(word, font=font) > maxw:
                piece = ""
                for ch in word:
                    if draw.textlength(piece + ch, font=font) <= maxw:
                        piece += ch
                    else:
                        lines.append(piece)
                        piece = ch
                cur = piece
            else:
                cur = word
        lines.append(cur)
    return lines


# ---------------------------------------------------------------------------------------------
# Chen chu kieu truyen tranh: CHU HOA, can giua, tu dung kich co chu vua long bong bong
# ---------------------------------------------------------------------------------------------
TS = {"caps": True, "fit": True, "scale": 100}
TALL_UP = set("ẤẦẨẪẬẾỀỂỄỆỐỒỔỖỘ")
_FNT = {}


def apply_typeset(cfg):
    t = (cfg or {}).get("typeset") or {}
    TS["caps"] = bool(t.get("caps", True))
    TS["fit"] = bool(t.get("fit", True))
    try:
        TS["scale"] = max(50, min(100, int(t.get("scale", 100))))
    except Exception:  # noqa
        TS["scale"] = 100
    ip = (cfg or {}).get("inpaint") or {}
    INP["engine"] = ip.get("engine", "auto") if ip.get("engine") in ("auto", "lama", "opencv") else "auto"
    INP["mask"] = "classic" if ip.get("mask") == "classic" else "ai"
    try:
        INP["grow"] = max(0, min(8, int(ip.get("grow", 3))))
    except Exception:  # noqa
        INP["grow"] = 3
    sm = (ip.get("seg_model", "") or "").strip().strip('"')
    if sm != INP.get("seg_model"):
        TextSeg._net, TextSeg._bad = None, False
    INP["seg_model"] = sm
    newm = (ip.get("model", "") or "").strip().strip('"')
    if newm != INP.get("model"):  # doi file model -> nap lai
        Lama._model, Lama._bad = None, False
    INP["model"] = newm


def _font(path, size):
    k = (path, size)
    f = _FNT.get(k)
    if f is None:
        if len(_FNT) > 600:
            _FNT.clear()
        f = _FNT[k] = ImageFont.truetype(path, size) if path else ImageFont.load_default()
    return f


def _pick_bubble(m, bw, bh, box_rel, lim):
    """Tu mask nhi phan m (1 = mau nen bong bong) chon thanh phan chua box, cat cac 'ro' (khe vien khung, nen xam sat bong bong)
    bang phep mo (opening) tang dan ban kinh cho den khi dien tich <= lim * dien tich box. Tra ve comp (uint8 0/1) hoac None."""
    bx1, by1, bx2, by2 = box_rel
    barea = float(max(1, bw * bh))
    r0 = max(2, int(0.045 * (bw * bh) ** 0.5))
    rmax = max(r0, int(0.30 * min(bw, bh)))
    radii = sorted({r0, int(r0 * 1.7) + 1, int(r0 * 2.6) + 1, int(r0 * 3.8) + 2, rmax})
    for r in radii:
        if r > rmax:
            break
        mo = cv2.morphologyEx(m, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * r + 1, 2 * r + 1)))
        n, lab = cv2.connectedComponents(mo, connectivity=4)
        inside = lab[max(0, by1):by2, max(0, bx1):bx2]
        if not (inside > 0).any():
            continue
        cnt = np.bincount(inside[inside > 0].ravel(), minlength=n)
        k = int(cnt.argmax())
        if cnt[k] < 0.35 * barea:
            continue
        comp = (lab == k).astype(np.uint8)
        cs, _ = cv2.findContours(comp, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        comp[:] = 0
        cv2.drawContours(comp, cs, -1, 1, thickness=-1)  # lap lo thung (chu, duoi bong bong...)
        if comp.sum() <= lim * barea:
            return comp
    return None


def _trim_spurs(comp, box_rel):
    """Cat cac 'ong khoi' manh (duoi bong bong, khe ho cua vien) dinh vao bong bong: mo voi ban kinh ~80% ban kinh noi tiep lon nhat."""
    dist = cv2.distanceTransform(comp, cv2.DIST_L2, 3)
    R = float(dist.max())
    rr = int(0.8 * R)
    if rr < 2:
        return comp
    mo = cv2.morphologyEx(comp, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * rr + 1, 2 * rr + 1)))
    n, lab = cv2.connectedComponents(mo, connectivity=4)
    if n <= 1:
        return comp
    bx1, by1, bx2, by2 = box_rel
    inside = lab[max(0, by1):by2, max(0, bx1):bx2]
    if not (inside > 0).any():
        return comp
    cnt = np.bincount(inside[inside > 0].ravel(), minlength=n)
    best = (lab == int(cnt.argmax())).astype(np.uint8)
    return best if best.sum() >= 0.5 * comp.sum() else comp


def bubble_mask(img, box, bg, others, used=None):
    """Tim phan ben trong bong bong / khung chu chua box (da xoa chu). Tra ve (mask uint8 0/1, goc x, goc y, che do).
    Thu dung sai mau tu CHAT -> long de nen xam/screentone sat bong bong khong bi tinh la long bong bong."""
    h, w = img.shape[:2]
    x1, y1, x2, y2 = box
    bw, bh = max(1, x2 - x1), max(1, y2 - y1)
    ex, ey = int(bw * 0.6) + 10, int(bh * 0.6) + 10
    X1, Y1, X2, Y2 = max(0, x1 - ex), max(0, y1 - ey), min(w, x2 + ex), min(h, y2 + ey)
    roi = img[Y1:Y2, X1:X2]
    gray = cv2.medianBlur(cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY), 5).astype(np.int16)  # lam mo cham screentone
    lum = int(0.299 * bg[0] + 0.587 * bg[1] + 0.114 * bg[2])
    # nhieu vung chu cung 1 bong bong: chia bong bong theo khoang cach den tung khung (Voronoi) de chu khong de len nhau
    yy, xx = np.mgrid[Y1:Y2, X1:X2].astype(np.float32)

    def rdist(b):
        dx = np.maximum(np.maximum(b[0] - xx, xx - b[2]), 0)
        dy = np.maximum(np.maximum(b[1] - yy, yy - b[3]), 0)
        return np.hypot(dx, dy)
    vor = []
    d0 = None
    for o in others:
        if box_inter(o, box) / float(max(1, bw * bh)) > 0.5 or o[2] < X1 or o[0] > X2 or o[3] < Y1 or o[1] > Y2:
            continue
        if d0 is None:
            d0 = rdist(box)
        vor.append(rdist(o) < d0)
    bx1, by1, bx2, by2 = x1 - X1, y1 - Y1, x2 - X1, y2 - Y1
    # canh manh (vien bong bong, net ve) tren anh da lam mo: dung de khong cho mask 'chui' qua cho vien nhat/dut
    g8 = np.clip(gray, 0, 255).astype(np.uint8)
    gmag = np.hypot(cv2.Sobel(g8, cv2.CV_32F, 1, 0, ksize=3), cv2.Sobel(g8, cv2.CV_32F, 0, 1, ksize=3))
    edge = cv2.dilate((gmag > 90).astype(np.uint8), np.ones((3, 3), np.uint8))
    comp = None
    for tol, lim, use_edge in ((14, 3.6, True), (14, 3.6, False), (26, 3.8, False), (40, 4.2, False)):
        m = (np.abs(gray - lum) <= tol).astype(np.uint8)
        m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
        if use_edge:
            m[edge > 0] = 0
        for v in vor:
            m[v] = 0
        if used is not None:  # cho da co chu cua vung khac
            m[used[Y1:Y2, X1:X2] > 0] = 0
        comp = _pick_bubble(m, bw, bh, (bx1, by1, bx2, by2), lim)
        if comp is not None:
            break
    if comp is not None:
        comp = _trim_spurs(comp, (bx1, by1, bx2, by2))
        pad = max(3, int(0.045 * (float(comp.sum()) ** 0.5)))  # chua le sat vien bong bong
        comp = cv2.erode(comp, np.ones((2 * pad + 1, 2 * pad + 1), np.uint8))
        if comp.sum() >= 0.5 * bw * bh:
            return comp, X1, Y1, "bubble"
    # khong thay bong bong ro rang -> dung chinh khung chu, no rong them mot chut
    comp = np.zeros(gray.shape, np.uint8)
    gx, gy = int(bw * 0.12) + 2, int(bh * 0.12) + 2
    comp[max(0, by1 - gy):by2 + gy, max(0, bx1 - gx):bx2 + gx] = 1
    return comp, X1, Y1, "box"


def _balanced_lines(widths, sw, W):
    """Ngat dong can bang (it dong cuoi mot tu le loi). Tra ve [(i, j)] hoac None neu co tu dai hon W."""
    n = len(widths)
    INF = float("inf")
    cost, nxt = [INF] * (n + 1), [n] * (n + 1)
    cost[n] = 0.0
    for i in range(n - 1, -1, -1):
        tot = 0.0
        for j in range(i, n):
            tot += widths[j] + (sw if j > i else 0)
            if tot > W:
                break
            slack = (W - tot) ** 2
            c = slack * (0.5 if j == n - 1 else 1.0) + cost[j + 1]
            if c < cost[i]:
                cost[i], nxt[i] = c, j + 1
    if cost[0] == INF:
        return None
    out, i = [], 0
    while i < n:
        out.append((i, nxt[i]))
        i = nxt[i]
    return out


def _row_halfwidths(mask, cx):
    """Voi moi hang: nua be rong lien tuc cua mask quanh cot cx (de chu doi xung qua cx khong tran ra ngoai)."""
    mh, mw = mask.shape[:2]
    hw = np.zeros(mh, np.float32)
    c = int(round(cx))
    if c < 0 or c >= mw:
        return hw
    for y in range(mh):
        row = mask[y]
        if not row[c]:
            continue
        z = np.flatnonzero(row[:c] == 0)
        left = c - (z[-1] + 1) if len(z) else c
        z2 = np.flatnonzero(row[c + 1:] == 0)
        right = z2[0] if len(z2) else (mw - c - 1)
        hw[y] = min(left, right) + 0.5
    return hw


def _dp_lines(widths, sw, Ws):
    """Chia dung n dong, dong k rong toi da Ws[k]; toi thieu hoa phan trong (chu lap day hinh bong bong). Tra ve (cost, [(i,j)])."""
    n, m = len(Ws), len(widths)
    if n > m or n <= 0:
        return None
    pre = [0.0]
    for w in widths:
        pre.append(pre[-1] + w)
    INF = float("inf")
    f = [[INF] * (m + 1) for _ in range(n + 1)]
    g = [[0] * (m + 1) for _ in range(n + 1)]
    f[0][0] = 0.0
    for k in range(1, n + 1):
        for j in range(k, m + 1):
            best, bi = INF, 0
            for i in range(k - 1, j):
                if f[k - 1][i] == INF:
                    continue
                ln = pre[j] - pre[i] + sw * (j - i - 1)
                if ln > Ws[k - 1]:
                    continue
                c = f[k - 1][i] + (Ws[k - 1] - ln) ** 2 * (0.5 if k == n else 1.0)
                if c < best:
                    best, bi = c, i
            f[k][j], g[k][j] = best, bi
    if f[n][m] == INF:
        return None
    out, j = [], m
    for k in range(n, 0, -1):
        i = g[k][j]
        out.append((i, j))
        j = i
    out.reverse()
    return f[n][m], out


def fit_text(text, mask, font_path, max_size, bias, caps, ls=0.0, lhm=None, min_size=8):
    """Xep chu THEO HINH bong bong: moi dong co be rong rieng (dong giua rong, dong tren/duoi hep lai nhu elip).
    Tim co chu lon nhat ma ca khoi van nam trong mask. Tra ve (size, lines, cx, cy, block_h, cap_top, lh)."""
    words = text.split()
    if not words:
        return None
    mh, mw = mask.shape[:2]
    ys, xs = np.nonzero(mask)
    if len(xs) == 0:
        return None
    dist = cv2.distanceTransform(mask, cv2.DIST_L2, 3)
    py, px = np.unravel_index(int(dist.argmax()), dist.shape)
    bases = [(float(bias[0]), float(bias[1])), (float(xs.mean()), float(ys.mean())), (float(px), float(py))]
    HW = {}
    for bx, _ in bases:
        k = int(round(bx))
        if k not in HW:
            HW[k] = _row_halfwidths(mask, k)
    centers = []
    for bx, by in bases:
        for off in (0.0, -0.07, 0.07, -0.14, 0.14):
            centers.append((int(round(bx)), by + off * mh))
    tall = any(c in TALL_UP for c in text)
    accent = any(ord(c) > 127 and c.isalpha() for c in text)
    nwords = len(words)

    def metrics(size):
        font = _font(font_path, size)
        widths = [font.getlength(w) + ls * len(w) for w in words]
        sw = font.getlength(" ") + ls
        lh = size * (lhm if lhm else (1.24 if tall else (1.16 if accent else 1.1)))
        try:
            t0, t1 = font.getbbox("H", anchor="la")[1], font.getbbox("H" if caps else "Hgjy", anchor="la")[3]
        except Exception:  # noqa
            t0, t1 = 0, size
        acc = size * (0.34 if tall else (0.22 if accent else 0.0)) if caps else 0.0
        return widths, sw, lh, t0, t1 - t0, acc

    def layouts(size):
        widths, sw, lh, t0, caph, acc = metrics(size)
        if max(widths) > mw:
            return [], (widths, sw, lh, t0, caph, acc)
        nmax = min(nwords, max(1, int(mh / lh)))
        res = []
        for cx, cy in centers:
            hw = HW[cx]
            for n in range(1, nmax + 1):
                bh = acc + (n - 1) * lh + caph
                top = cy - bh / 2.0
                if top < 0 or top + bh > mh:
                    continue
                Ws, ok = [], True
                for k in range(n):
                    ya, yb = int(top + k * lh), int(np.ceil(top + k * lh + acc + caph))
                    if ya < 0 or yb > mh or yb <= ya:
                        ok = False
                        break
                    Ws.append(2.0 * float(hw[ya:yb].min()) - 2.0)
                if not ok or min(Ws) < min(widths) * 0.5:
                    continue
                j, used_lines = 0, 0
                for k in range(n):
                    tot, cnt = 0.0, 0
                    while j < nwords:
                        add = widths[j] + (sw if cnt else 0)
                        if tot + add <= Ws[k]:
                            tot += add
                            j += 1
                            cnt += 1
                        else:
                            break
                    if cnt == 0:
                        break
                    used_lines = k + 1
                    if j == nwords:
                        break
                if j == nwords and used_lines == n:
                    res.append((cx, cy, n, Ws, top, bh))
        return res, (widths, sw, lh, t0, caph, acc)

    lo = int(min_size)
    hi = lo if min_size >= max_size else max(lo + 1, int(max_size))
    best_size = 0
    while lo <= hi:
        mid = (lo + hi) // 2
        r, _ = layouts(mid)
        if r:
            best_size, lo = mid, mid + 1
        else:
            hi = mid - 1
    if best_size == 0:
        return None
    cands, (widths, sw, lh, t0, caph, acc) = layouts(best_size)
    best, bscore = None, 1e18
    for cx, cy, n, Ws, top, bh in cands:
        r = _dp_lines(widths, sw, Ws)
        if r is None:
            continue
        cost, rng = r
        score = cost / max(1.0, sum(w * w for w in Ws)) + 0.012 * n \
            + 0.4 * (((cx - bias[0]) ** 2 + (cy - bias[1]) ** 2) ** 0.5) / max(1.0, mh)
        if score < bscore:
            bscore = score
            best = (best_size, [" ".join(words[i:j]) for i, j in rng], float(cx), float(cy), bh, t0 - acc, lh)
    return best


_CANVAS = {}
STYLE_KEYS = ("font", "bold", "italic", "underline", "size", "align", "lh", "ls", "color", "caps", "rot")


def clean_style(d):
    """Lam sach kieu chu cua 1 vung (tu thanh cong cu). Chi giu gia tri hop le, bo gia tri mac dinh."""
    out = {}
    if not isinstance(d, dict):
        return out
    f = str(d.get("font") or "").strip()
    if f and f.lower().endswith((".ttf", ".otf", ".ttc")) and os.path.isfile(f):
        out["font"] = f
    for k in ("bold", "italic", "underline"):
        if d.get(k):
            out[k] = True
    if d.get("caps") is not None and d.get("caps") != "":
        out["caps"] = bool(d.get("caps"))
    try:
        v = float(d.get("size") or 0)
        if v > 0:
            out["size"] = max(6.0, min(400.0, round(v, 1)))
    except Exception:  # noqa
        pass
    if d.get("align") in ("left", "right"):
        out["align"] = d["align"]
    try:
        v = float(d.get("lh") or 0)
        if v > 0:
            out["lh"] = max(0.6, min(3.0, round(v, 2)))
    except Exception:  # noqa
        pass
    try:
        v = float(d.get("ls") or 0)
        if abs(v) > 1e-6:
            out["ls"] = max(-5.0, min(50.0, round(v, 2)))
    except Exception:  # noqa
        pass
    try:
        v = float(d.get("rot") or 0)
        v = v % 360.0
        v = v - 360.0 if v > 180.0 else v  # ve khoang -180..180
        if abs(v) >= 0.5:
            out["rot"] = round(v, 1)
    except Exception:  # noqa
        pass
    c = str(d.get("color") or "").strip()
    if re.fullmatch(r"#[0-9a-fA-F]{6}", c):
        out["color"] = c.lower()
    return out


def _line_w(font, text, ls):
    return font.getlength(text) + (ls * len(text) if ls else 0.0)


def _txt(d, x, y, text, font, fill, ls, sw, sf):
    if not ls:
        d.text((x, y), text, font=font, fill=fill, anchor="la", stroke_width=sw, stroke_fill=sf)
        return
    for ch in text:
        d.text((x, y), ch, font=font, fill=fill, anchor="la", stroke_width=sw, stroke_fill=sf)
        x += font.getlength(ch) + ls


def _draw_line(draw, x, y, text, font, size, fill, stroke, outline, st, align="center"):
    """Ve 1 dong chu. x = tam / mep trai / mep phai (theo align), y = dinh dong. Ho tro dam, nghieng, gach chan, gian chu."""
    ls = float(st.get("ls") or 0.0)
    w = _line_w(font, text, ls)
    x0 = x if align == "left" else (x - w if align == "right" else x - w / 2.0)
    bold = bool(st.get("bold"))
    bs = int(size / 26.0) if bold else 0  # chu lon: vien cung mau; chu nho: ve lech 1px (tranh bi lem)
    ow = (2 if size >= 14 else 1) if outline else 0
    asc = font.getmetrics()[0]

    def paint(d, ox, oy):
        if outline:
            _txt(d, ox, oy, text, font, stroke, ls, ow + bs, stroke)
        _txt(d, ox, oy, text, font, fill, ls, bs, fill)
        if bold and bs == 0:
            _txt(d, ox + 1, oy, text, font, fill, ls, 0, fill)
        if st.get("underline"):
            uy = oy + asc + max(1.0, size * 0.1)
            d.line([(ox, uy), (ox + w, uy)], fill=fill, width=max(1, int(size / 14)))
    pil = _CANVAS.get("pil")
    if st.get("italic") and pil is not None:
        pad = int(size * 0.6) + ow + bs + 6
        layer = Image.new("RGBA", (int(w) + 2 * pad, int(size * 1.7) + 2 * pad), (0, 0, 0, 0))
        paint(ImageDraw.Draw(layer), pad, pad)
        k, by = 0.22, pad + asc
        layer = layer.transform(layer.size, Image.AFFINE, (1, k, -k * by, 0, 1, 0), resample=Image.BICUBIC)
        pil.paste(layer, (int(round(x0 - pad)), int(round(y - pad))), layer)
    else:
        paint(draw, x0, y)


def _typeset_rot(text, box, font_path, bg, complex_bg, st):
    """Xoay chu: dung chu (da fit trong khung chu nhat) len lop trong suot roi xoay quanh tam khung.
    Khung chu nhat dung de xep chu duoc chon sao cho SAU KHI xoay vua khit khung (90/270: doi chieu rong/cao)."""
    import math
    x1, y1, x2, y2 = box
    W, H = max(8, x2 - x1), max(8, y2 - y1)
    rot = ((float(st["rot"]) + 180.0) % 360.0) - 180.0
    th = math.radians(rot)
    c, sn = abs(math.cos(th)), abs(math.sin(th))
    A, B = (H, W) if int(round(rot / 90.0)) % 2 else (W, H)
    k = min(W / max(1e-6, A * c + B * sn), H / max(1e-6, A * sn + B * c))
    a, b = max(8, int(A * k)), max(8, int(B * k))
    layer = Image.new("RGBA", (a, b), (0, 0, 0, 0))
    base = _CANVAS.get("pil")
    st2 = {k_: v for k_, v in st.items() if k_ != "rot"}
    _CANVAS["pil"] = layer
    try:
        size = typeset(ImageDraw.Draw(layer), text, [0, 0, a, b], font_path, bg, np.zeros((b, a, 3), np.uint8), (), "",
                       complex_bg, None, None, False, st2, True)
    finally:
        _CANVAS["pil"] = base
    rl = layer.rotate(-rot, resample=Image.BICUBIC, expand=True)  # rot > 0: xoay theo chieu kim dong ho
    cx, cy = (x1 + x2) / 2.0, (y1 + y2) / 2.0
    pos = (int(round(cx - rl.width / 2.0)), int(round(cy - rl.height / 2.0)))
    grab = _CANVAS.get("grab")
    if grab is not None:  # xem truoc khi keo xoay: chi lay lop chu, khong dan vao trang
        grab.append((rl, pos))
    elif base is not None:
        base.paste(rl, pos, rl)
    return size


def typeset(draw, text, box, font_path, bg, img=None, others=(), src="", complex_bg=False, cap_limit=None, used=None,
            dry=False, style=None, manual=False):
    """Chen 1 doan chu vao bong bong. manual=True: nguoi dung da keo khung -> chu nam DUNG trong khung do (khong tu tim bong bong).
    style: kieu chu rieng cua vung (font, dam, nghieng, gach chan, co chu, can le, gian dong, gian chu, mau). Tra ve co chu da dung."""
    st = style or {}
    if st.get("rot") and abs(float(st["rot"])) >= 0.5:
        if not dry:
            return _typeset_rot(text, box, font_path, bg, complex_bg, st)
        manual = True
    text = norm_text(text)
    caps = TS["caps"] if st.get("caps") is None else bool(st.get("caps"))
    if caps:
        text = text.upper()
    font_path = choose_font(st.get("font") or font_path, text)
    x1, y1, x2, y2 = box
    lum = 0.299 * bg[0] + 0.587 * bg[1] + 0.114 * bg[2]
    fill, stroke = ((0, 0, 0), (255, 255, 255)) if lum > 128 else ((255, 255, 255), (0, 0, 0))
    if st.get("color"):
        c = st["color"]
        fill = (int(c[1:3], 16), int(c[3:5], 16), int(c[5:7], 16))
        stroke = (0, 0, 0) if (0.299 * fill[0] + 0.587 * fill[1] + 0.114 * fill[2]) > 128 else (255, 255, 255)
    ls = float(st.get("ls") or 0.0)
    lhm = float(st.get("lh") or 0.0) or None
    fixed = int(round(float(st.get("size") or 0.0)))
    align = st.get("align") or "center"
    res = None
    if img is not None and font_path and (TS["fit"] or manual):
        try:
            bw, bh = x2 - x1, y2 - y1
            if manual:
                pd = 2 if min(bw, bh) > 24 else 0
                mask = np.zeros((max(1, bh), max(1, bw)), np.uint8)
                mask[pd:bh - pd, pd:bw - pd] = 1
                ox, oy = x1, y1
                bias, cap = (bw / 2.0, bh / 2.0), max(10, bh)
            else:
                mask, ox, oy, mode = bubble_mask(img, box, bg, others, used)
                ph = img.shape[0]
                cap = 0.045 * ph
                if src:
                    cap = min(cap, 1.35 * (bw * bh / (max(4, len(src)) * 0.62)) ** 0.5)
                if cap_limit:
                    cap = min(cap, cap_limit)
                cap = max(12, min(cap, 0.5 * min(mask.shape[:2])))
                bias = ((x1 + x2) / 2.0 - ox, (y1 + y2) / 2.0 - oy)
                if mode == "bubble":  # can giua theo bong bong (khung chu thuong lech len tren/xuong duoi so voi long bong)
                    ys_, xs_ = np.nonzero(mask)
                    if len(xs_):
                        bias = (0.3 * bias[0] + 0.7 * float(xs_.mean()), 0.3 * bias[1] + 0.7 * float(ys_.mean()))
            if fixed:
                res = fit_text(text, mask, font_path, fixed, bias, caps, ls, lhm, min_size=fixed)
            else:
                res = fit_text(text, mask, font_path, cap, bias, caps, ls, lhm)
            if res:
                res = (res[0], res[1], res[2] + ox, res[3] + oy, res[4], res[5], res[6])
        except Exception:  # noqa
            res = None
    if dry:
        return res[0] if res else 0
    if res:
        size, lines, cx, cy, bh_, ctop, lh = res
        font = _font(font_path, size)
        if TS["scale"] < 100 and not fixed:
            k = TS["scale"] / 100.0
            size = max(8, int(size * k))
            font = _font(font_path, size)
            lh *= k
            ctop *= k
            bh_ *= k
        top = cy - bh_ / 2.0
        bwid = max(_line_w(font, ln, ls) for ln in lines)
        if used is not None:
            ux1, uy1 = int(max(0, cx - bwid / 2 - 3)), int(max(0, top - 3))
            used[uy1:int(top + bh_ + 3), ux1:int(cx + bwid / 2 + 3)] = 1
        ax = cx if align == "center" else (cx - bwid / 2.0 if align == "left" else cx + bwid / 2.0)
        for i, ln in enumerate(lines):
            _draw_line(draw, ax, top - ctop + i * lh, ln, font, size, fill, stroke, complex_bg, st, align)
        return size
    # --- cach cu: vua khung chu (khi tat tu co chu hoac khong tim duoc bong bong). Khong bao gio cat tu giua chung.
    pw, ph = int((x2 - x1) * 0.06), int((y2 - y1) * 0.06)
    x1, y1, x2, y2 = x1 - pw, y1 - ph, x2 + pw, y2 + ph
    w, h = max(10, x2 - x1 - 4), max(10, y2 - y1 - 2)
    words = text.split() or [""]
    lhf = lhm or 1.12
    chosen = None
    for size in ([max(6, fixed)] if fixed else range(min(h, 48), 7, -1)):
        font = ImageFont.truetype(font_path, size) if font_path else ImageFont.load_default()
        if not fixed and max(draw.textlength(wd, font=font) for wd in words) > w:
            continue
        lines = wrap_text(draw, text, font, w)
        if fixed or len(lines) * size * lhf <= h:
            chosen = (size, font, lines)
            break
    if chosen is None:  # khung qua nho: giu co chu nho nhat doc duoc va no khung ngang cho vua tu dai nhat
        size = 9 if min(h, 48) >= 9 else 8
        font = ImageFont.truetype(font_path, size) if font_path else ImageFont.load_default()
        w = max(w, int(max(draw.textlength(wd, font=font) for wd in words)) + 4)
        chosen = (size, font, wrap_text(draw, text, font, w))
    size, font, lines = chosen
    lh = size * lhf
    y = (y1 + y2) / 2 - lh * len(lines) / 2
    bwid = max(_line_w(font, ln, ls) for ln in lines)
    cxm = (x1 + x2) / 2.0
    ax = cxm if align == "center" else (cxm - bwid / 2.0 if align == "left" else cxm + bwid / 2.0)
    for ln in lines:
        _draw_line(draw, ax, y, ln, font, size, fill, stroke, True, st, align)
        y += lh
    return size


_CLEAN = {}  # cache nen DA XOA CHU cua trang vua ve (chi giu 1 trang): keo/chinh kieu chu khong phai xoa + inpaint lai


_RLOCK = threading.RLock()  # render_page / xem truoc khi xoay dung chung _CANVAS, _CLEAN: khong chay chong nhau


def _prepare_clean(page):
    """Anh da xoa chu goc (theo ebox) + thong tin nen tung vung. Dung cache neu ebox khong doi."""
    todo = [r for r in page.regions if r["dst"].strip()]
    hh, ww = page.bgr.shape[:2]
    for r in page.regions:
        if not r.get("ebox"):
            r["ebox"] = list(r["box"])
    ekey = (page.id, tuple(tuple(int(v) for v in r["ebox"]) for r in todo), INP["engine"], INP["mask"], INP.get("grow"),
            INP.get("model"), INP.get("seg_model"), page.bgr.shape)
    if _CLEAN.get("key") == ekey:
        clean, info = _CLEAN["img"], _CLEAN["info"]
        img = clean
    else:
        img = page.bgr.copy()
        # no rong 2px de xoa sach vien chu con sot
        seg = None
        if INP["mask"] == "ai" and todo:
            seg = getattr(page, "seg", None)
            if seg is None or seg.shape[:2] != (hh, ww):
                seg = TextSeg.mask(page.bgr)  # tinh 1 lan / trang, giu lai cho cac lan ve lai
                page.seg = seg
        lmask = np.zeros((hh, ww), np.uint8) if INP["engine"] != "opencv" else None
        cboxes = []
        for r in todo:
            ex = r["ebox"]
            cboxes.append((max(0, int(ex[0]) - 2), max(0, int(ex[1]) - 2), min(ww, int(ex[2]) + 2), min(hh, int(ex[3]) + 2)))
        info = [clean_region(img, cb, lmask, seg) for cb in cboxes]
        if lmask is not None and lmask.any():
            ok = False
            try:
                ok = lama_inpaint(img, lmask.copy(), cboxes)
            except Exception as e:  # noqa
                Lama._bad = True
                SAY("LaMa lỗi (%s) → dùng OpenCV." % str(e)[:140])
            if not ok:  # du phong: OpenCV
                img[:] = cv2.inpaint(img, lmask, 3, cv2.INPAINT_TELEA)
        clean = img.copy()  # anh da xoa chu: dung de do hinh bong bong
        _CLEAN.clear()
        _CLEAN.update({"key": ekey, "img": clean, "info": info})
    return todo, clean, info


def render_page(page, font_path, skip=None, preview=False):
    """Xoa chu goc (theo r['ebox'] = vung chu goc luc detect, KHONG doi khi nguoi dung keo khung) roi chen ban dich theo r['box'].
    skip: tap chi so vung KHONG ve chu; preview=True: tra ve anh PIL, khong ghi vao page."""
    with _RLOCK:
        return _render_page(page, font_path, skip or (), preview)


def region_layer(page, font_path, i, rot):
    """Lop chu (RGBA, da xoay `rot` do) cua vung i va vi tri dan (x, y). Dung cho xem truoc dong bo khi keo xoay."""
    with _RLOCK:
        todo, clean, info = _prepare_clean(page)
        r = page.regions[i]
        if not r["dst"].strip() or r not in todo:
            return None
        bg, cplx = info[[id(x) for x in todo].index(id(r))]
        st = dict(r.get("style") or {})
        st["rot"] = float(rot)
        grab = []
        _CANVAS["grab"] = grab
        try:
            _typeset_rot(r["dst"], r["box"], font_path, bg, cplx, st)
        finally:
            _CANVAS.pop("grab", None)
        return grab[0] if grab else None


def _render_page(page, font_path, skip=(), preview=False):
    todo, clean, info = _prepare_clean(page)
    skipped = {id(page.regions[k]) for k in skip if 0 <= k < len(page.regions)}
    hh, ww = page.bgr.shape[:2]
    pil = Image.fromarray(cv2.cvtColor(clean, cv2.COLOR_BGR2RGB))
    _CANVAS["pil"] = pil
    draw = ImageDraw.Draw(pil)
    boxes = [r["box"] for r in page.regions]

    def others_of(r):
        return [b for b in boxes if b is not r["box"] and b != r["box"]]

    def kw(r):
        return {"style": r.get("style") or None, "manual": bool(r.get("manual") or (r.get("style") or {}).get("rot"))}
    cap_limit = None
    auto = [(r, inf) for r, inf in zip(todo, info) if not r.get("manual") and not (r.get("style") or {}).get("size") and not (r.get("style") or {}).get("rot")]
    if TS["fit"] and len(auto) >= 3:
        # luot 1: do thu co chu cua tung vung -> dua co chu cua cac bong bong ve gan nhau (khong vot qua 1.5x trung vi)
        sizes = [typeset(draw, r["dst"], r["box"], font_path, bg, clean, others_of(r), r.get("src", ""), cplx, dry=True, **kw(r))
                 for r, (bg, cplx) in auto]
        vals = sorted(v for v in sizes if v > 0)
        if len(vals) >= 3:
            cap_limit = 1.5 * vals[len(vals) // 2]
    used = np.zeros((hh, ww), np.uint8)
    order = sorted(range(len(todo)), key=lambda i: -len(todo[i]["dst"]))  # chu dai uu tien chon cho truoc
    for i in order:
        r, (bg, cplx) = todo[i], info[i]
        if id(r) in skipped:
            continue
        sz = typeset(draw, r["dst"], r["box"], font_path, bg, clean, others_of(r), r.get("src", ""), cplx,
                     cap_limit=None if (r.get("manual") or (r.get("style") or {}).get("size") or (r.get("style") or {}).get("rot")) else cap_limit, used=used, **kw(r))
        if not preview:
            r["fs"] = int(sz or 0)
    for r in page.regions:
        if not r["dst"].strip():
            r.pop("fs", None)
    if preview:
        return pil
    page.result = pil
    page.ver += 1


class Page:
    _n = 0

    def __init__(self, name, data, rel="", root=""):
        Page._n += 1
        self.id, self.name, self.ver = Page._n, name, 1
        self.rel, self.root, self._thumb = rel or name, root, None
        self.bgr = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
        if self.bgr is None:
            raise ValueError("Không đọc được ảnh: " + name)
        self.regions, self.result, self.lang = [], None, None

    @property
    def orig(self):  # tao khi can, khong giu them 1 ban sao trong RAM (quan trong khi nhap ca thu muc)
        return Image.fromarray(cv2.cvtColor(self.bgr, cv2.COLOR_BGR2RGB))

    def crop(self, box):
        x1, y1, x2, y2 = [int(v) for v in box]
        return Image.fromarray(cv2.cvtColor(np.ascontiguousarray(self.bgr[y1:y2, x1:x2]), cv2.COLOR_BGR2RGB))

    def info(self):
        h, w = self.bgr.shape[:2]
        return {"id": self.id, "name": self.name, "w": w, "h": h, "ver": self.ver, "has": self.result is not None,
                "lang": self.lang, "regions": self.regions, "rel": self.rel}


class Engines:
    """Giu model da nap de khong phai nap lai moi lan chay."""

    def __init__(self):
        self.say, self._det, self._ocr, self._tr = print, None, {}, {}

    def _say(self, m):
        self.say(m)

    def detector(self, cfg):
        p, m = (cfg.get("detector") or "").strip(), cfg.get("detect_mode", "both")
        cu = use_cuda(cfg)
        if self._det is None or (self._det.path, self._det.mode, self._det.cuda) != (p, m, cu):
            self._det = Detector(p, m, cu)
        return self._det

    def ocr(self, cfg):
        k = json.dumps([cfg["ocr"], cfg["gguf"]], sort_keys=True)
        if k not in self._ocr:
            self._ocr = {k: OCR(cfg["ocr"], cfg, self._say)}
        return self._ocr[k]

    def release_translator(self):
        """Giai phong translator local dang cache khi doi engine; khong dung OCR/VLM."""
        old = list(self._tr.values())
        self._tr.clear()
        released = 0
        for translator in old:
            unload = getattr(translator, "unload", None)
            if callable(unload):
                try:
                    unload()
                    released += 1
                except Exception:  # noqa
                    pass
        return released

    def translator(self, cfg):
        c = cfg["tr"]
        k = json.dumps([c, cfg["gguf"]], sort_keys=True)
        if k not in self._tr:
            e = c["engine"]
            gl_text = str(c.get("glossary") or "")
            if e in ("llm", "gguf") and gl_text.strip():  # LLM co prompt: dua tu dien vao chi dan
                import copy
                cfg = copy.deepcopy(cfg)
                c = cfg["tr"]
                c["instructions"] = (str(c.get("instructions") or "").strip() + "\n\n" + glossary_prompt(gl_text)).strip()
            t = (LLMTranslator(c) if e == "llm" else HFTranslator(c["hf_model"]) if e == "hf"
                 else GGUFTranslator(cfg, self._say) if e == "gguf"
                 else GCloudTranslate(c.get("gcloud_key", ""), self._say) if e == "gcloud"
                 else MicrosoftEdgeTranslate(self._say) if e == "edge" else GTranslate(self._say))
            gl = Glossary(gl_text)
            if gl and e not in ("llm", "gguf"):  # Google / Microsoft / HF: khong co prompt -> bao ve thuat ngu bang ten gia
                t = GlossaryTranslator(t, gl)
            self._tr = {k: t}
        return self._tr[k]


def ocr_region(ocr, p, r, lang):
    """OCR 1 vung; vien du rong de khong cat mat chu sat mep; neu rong thi thu lai voi vien rong hon + phong to."""
    H, W = p.bgr.shape[:2]
    bx, res = r["box"], ("", None)
    side = max(bx[2] - bx[0], bx[3] - bx[1])
    for pad, up in ((max(8, int(side * 0.05)), 1.0), (max(20, int(side * 0.12)), 1.6)):
        crop = p.crop((max(0, bx[0] - pad), max(0, bx[1] - pad), min(W, bx[2] + pad), min(H, bx[3] + pad)))
        if up != 1.0:
            crop = crop.resize((int(crop.width * up), int(crop.height * up)), Image.LANCZOS)
        res = ocr.read(crop, lang or "auto")
        if res[0].strip():
            return res
    return res


STAGES = ("detect", "ocr", "translate", "render")


def _stage_set(stages):
    """Tap cac buoc can chay: detect (tim vung), ocr, translate (dich), render (xoa chu + chen chu)."""
    s = {x for x in (stages or STAGES) if x in STAGES}
    return s or set(STAGES)


def _can_detect(sg, redetect):
    # OCR can co vung chu: neu chi chon OCR ma trang chua co vung thi van tu tim vung
    return bool(redetect or sg & {"detect", "ocr"})


def _reset_for_stages(p, sg):
    if "ocr" in sg:
        for r in p.regions:
            r["src"] = r["dst"] = ""
    elif "translate" in sg:
        for r in p.regions:
            r["dst"] = ""


def _translation_context_key(page):
    """Context chi duoc chia se giua cac trang cung thu muc chapter."""
    root = os.path.normcase(os.path.normpath(str(getattr(page, "root", "") or "")))
    rel = str(getattr(page, "rel", "") or getattr(page, "name", "page")).replace("\\", "/")
    chapter_dir = os.path.dirname(rel) or "."
    chapter_dir = os.path.normcase(os.path.normpath(chapter_dir))
    return root, chapter_dir


def _append_context(history, texts):
    history.extend(" ".join(str(text or "").split()) for text in texts if str(text or "").strip())
    del history[:-ContextualTranslationMixin.CONTEXT_HISTORY_SIZE]


# ===================== Tien xu ly / hau xu ly dich: lam sach OCR, tu dien thuat ngu, thu tu doc =====================
try:
    import wordninja as _wn
    _WN_COST = _wn.DEFAULT_LANGUAGE_MODEL._wordcost
    _WN_N = len(_WN_COST)
except Exception:  # noqa
    _wn, _WN_COST, _WN_N = None, {}, 1


def _wn_rank(word):
    """Hang tan suat (xap xi) cua tu tieng Anh; None neu khong co trong tu dien."""
    c = _WN_COST.get(word)
    return None if c is None else math.exp(c) / math.log(max(3, _WN_N))


def _split_glued(token):
    """'ITWOULD' -> 'IT WOULD'. Chi tach khi moi manh la tu tieng Anh THONG DUNG (tranh cat ten rieng nhu SAOTOME)."""
    low = token.lower()
    if _wn is None or low in _WN_COST and (_wn_rank(low) or 1e9) < 60000:
        return token
    parts = _wn.split(low)
    if not (2 <= len(parts) <= 4) or "".join(parts) != low:
        return token
    for i, w in enumerate(parts):
        r = _wn_rank(w)
        if r is None or r > 20000 or (len(w) == 1 and (w not in ("a", "i") or i == len(parts) - 1)):
            return token
    if len(parts[-1]) < 2:  # duoi 1 chu cai thua: thuong la ten bi OCR them chu (CHRISTINAA)
        return token
    return " ".join(parts).upper() if token.isupper() else " ".join(parts)


def clean_ocr_text(text):
    """Don dep chu OCR truoc khi dich: bo khoang trang thua, tach cac tu dinh lien (OCR lam mat dau cach: ITWOULD, THELIBRARY)."""
    t = " ".join(str(text or "").split())
    if not t:
        return t
    letters = sum(ch.isalpha() and ch.isascii() for ch in t)
    if _wn is not None and letters >= 0.6 * max(1, sum(ch.isalpha() for ch in t)) and letters >= 7:
        t = re.sub(r"[A-Za-z]{7,}", lambda m: _split_glued(m.group(0)) if (m.group(0).isupper() or m.group(0).islower()) else m.group(0), t)
    return t


_GLO_SYL1 = ("Zor", "Qel", "Bra", "Vex", "Nyr", "Kal", "Mor", "Tyr", "Qui", "Dra")
_GLO_SYL2 = ("vak", "min", "thos", "ul", "dal", "trix", "vane", "elle", "lon", "xen")


def parse_glossary(text):
    """Moi dong: 'goc = dich' (hoac 'goc => dich'). Dong chi co 'goc' = giu nguyen (khong dich ten rieng). '#' = ghi chu."""
    out = []
    for raw in str(text or "").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        m = re.split(r"\s*(?:=>|->|=|→|\t)\s*", line, maxsplit=1)
        src = m[0].strip()
        dst = m[1].strip() if len(m) > 1 and m[1].strip() else src
        if src:
            out.append((src, dst))
    out.sort(key=lambda x: -len(x[0]))  # cum dai truoc
    return out


class Glossary:
    """Bao ve thuat ngu bang 'ten gia' truoc khi gui cho Google/Microsoft (cac dich vu nay khong co prompt), roi thay bang ban dich cua ban.
    Neu dich vu lam mat/sua ten gia thi KHONG dung ket qua do: dich lai cau goc va chi thay thuat ngu neu con nguyen van."""

    def __init__(self, text):
        self.entries = parse_glossary(text)
        self.rx = []
        for src, dst in self.entries:
            latin = bool(re.search(r"[A-Za-z0-9]", src))
            pat = (r"(?<![A-Za-z0-9])" + re.escape(src) + r"(?![A-Za-z0-9])") if latin else re.escape(src)
            self.rx.append((re.compile(pat, re.IGNORECASE), src, dst))

    def __bool__(self):
        return bool(self.entries)

    @staticmethod
    def _token(i):
        return _GLO_SYL1[i % 10] + _GLO_SYL2[(i // 10 + i) % 10] + ("" if i < 100 else str(i))

    def protect(self, texts):
        """-> (cac chuoi da thay thuat ngu bang ten gia, {ten gia: ban dich}). Cung 1 thuat ngu = cung 1 ten gia trong ca lan goi."""
        table, used = {}, {}
        outs = []
        for t in texts:
            cur = str(t or "")
            for rx, src, dst in self.rx:
                def sub(m, dst=dst, src=src):
                    key = src.lower()
                    if key not in table:
                        table[key] = self._token(len(table))
                        used[table[key]] = dst
                    tok = table[key]
                    return tok.upper() if (m.group(0).isupper() and len(m.group(0)) > 1) else tok
                cur = rx.sub(sub, cur)
            outs.append(cur)
        return outs, used

    @staticmethod
    def restore(text, used, expected):
        """Thay ten gia bang ban dich. Tra ve None neu thieu mot ten gia can co trong `expected` (tuc dich vu da lam hong no)."""
        out = str(text or "")
        for tok in expected:
            if not re.search(re.escape(tok), out, re.IGNORECASE):
                return None
        for tok, dst in used.items():
            out = re.sub(re.escape(tok), lambda _m, d=dst: d, out, flags=re.IGNORECASE)
        return out

    def soft(self, original, translated):
        """Du phong: thuat ngu goc con nguyen van trong ban dich (ten rieng khong bi dich) thi doi sang cach viet trong tu dien."""
        out = str(translated or "")
        for rx, src, dst in self.rx:
            if rx.search(original):
                out = rx.sub(lambda _m, d=dst: d, out)
        return out


class GlossaryTranslator:
    """Boc 1 translator (Google/Microsoft/...) de ap dung tu dien thuat ngu. Giu nguyen giao dien translate_many / translate_contextual_many."""

    def __init__(self, inner, glossary):
        self.inner, self.g = inner, glossary

    def __getattr__(self, name):
        attr = getattr(self.inner, name)  # AttributeError neu inner khong co -> hasattr() van dung
        if name == "translate_many":
            return self._translate_many
        if name == "translate_contextual_many":
            return self._contextual_many
        if name == "translate":
            return lambda text, tl="vi", sl="auto": self._translate_many([text], tl, sl)[0]
        return attr

    def _finish(self, originals, protected, outs, used, redo):
        fixed = []
        for orig, prot, out in zip(originals, protected, outs):
            expected = [tok for tok in used if re.search(re.escape(tok), prot, re.IGNORECASE)]
            if not orig.strip() or not expected:
                fixed.append(out)
                continue
            got = self.g.restore(out, used, expected)
            if got is None:  # ten gia bi mat: dich lai khong bao ve, roi chi thay thuat ngu con nguyen van
                got = self.g.soft(orig, redo(orig))
            fixed.append(got)
        return fixed

    def _translate_many(self, texts, tl="vi", sl="auto", **kw):
        texts = [str(t or "") for t in texts]
        protected, used = self.g.protect(texts)
        if not used:
            return self.inner.translate_many(texts, tl, sl, **kw)
        outs = self.inner.translate_many(protected, tl, sl, **kw)
        return self._finish(texts, protected, outs, used, lambda o: self.inner.translate_many([o], tl, sl, **kw)[0])

    def _contextual_many(self, texts, tl="vi", sl="auto", context=None, fresh=False):
        texts = [str(t or "") for t in texts]
        ctx = [str(t or "") for t in (context or [])]
        both, used = self.g.protect(ctx + texts)
        if not used:
            return self.inner.translate_contextual_many(texts, tl, sl, context=ctx, fresh=fresh)
        pctx, ptexts = both[:len(ctx)], both[len(ctx):]
        outs = self.inner.translate_contextual_many(ptexts, tl, sl, context=pctx, fresh=fresh)
        return self._finish(texts, ptexts, outs, used, lambda o: self.inner.translate_many([o], tl, sl)[0])


def glossary_prompt(text):
    """Dang van ban de nhet vao chi dan cua LLM/GGUF."""
    rows = parse_glossary(text)
    if not rows:
        return ""
    return "Glossary (always use exactly these translations; if target equals source, keep it untranslated):\n" + "\n".join(
        "- %s => %s" % (a, b) for a, b in rows)


def reading_order(page, lang=None):
    """Chi so vung theo thu tu DOC cua trang (chi dung de chia nhom dich ngu canh; khong doi thu tu vung trong giao dien).
    Manga tieng Nhat doc phai -> trai; cac truyen khac (Anh/Han/Trung, webtoon) doc trai -> phai; trang rat dai (webtoon) doc tren -> duoi."""
    idx = [k for k, r in enumerate(page.regions) if r.get("src")]
    try:
        H, W = page.bgr.shape[:2]
        for k in idx:
            assert len(page.regions[k]["box"]) == 4
    except Exception:  # noqa  (trang gia / thieu kich thuoc: giu thu tu hien co)
        return idx
    rtl = (lang or getattr(page, "lang", None) or "ja") in ("ja", "jpn", "jp")

    def key(k):
        b = page.regions[k]["box"]
        cx, cy = (b[0] + b[2]) / 2.0, (b[1] + b[3]) / 2.0
        if H > 2.2 * W:  # webtoon
            return (round(cy / max(1.0, W * 0.25)), cx if not rtl else -cx)
        return (round(cy / max(1.0, H / 8.0)), -cx if rtl else cx)
    return sorted(idx, key=key)


def run_pipeline(pages, cfg, eng, only_missing, say, redetect, tick, cancelled, sg=None):
    """Chay song song 3 cong doan: [tim vung] -> [OCR, nang nhat, dung GPU] -> [dich online + ve lai, dung CPU/mang].
    Trang n duoc dich/ve trong khi trang n+1 dang OCR tren GPU, nen CPU va GPU khong phai doi nhau."""
    import queue
    tl, sl = cfg["target"], cfg["source"]
    sg = sg or set(STAGES)
    det = eng.detector(cfg) if _can_detect(sg, redetect) else None
    ocr = eng.ocr(cfg) if "ocr" in sg else None
    font, errs = (find_font(cfg) if "render" in sg else None), []
    try:
        tr = eng.translator(cfg) if "translate" in sg else None
    except Exception as ex:  # noqa
        return [str(ex)]
    q1, q2, total, lock = queue.Queue(maxsize=3), queue.Queue(maxsize=3), len(pages), threading.Lock()
    st = {"done": 0, "lang": None}
    context_by_chapter = {}

    def finish(p, ex=None, tag=""):
        with lock:
            if ex is not None:
                errs.append("%s: %s" % (p.name, ex))
                say(tag + "lỗi: %s" % ex)
            st["done"] += 1
            tick(st["done"], total)

    def s_detect():
        try:
            for n, p in enumerate(pages, 1):
                if cancelled():
                    break
                tag = "[%d/%d] %s: " % (n, total, p.name)
                try:
                    if (not p.regions or redetect) and _can_detect(sg, redetect):
                        say(tag + "đang tìm vùng chữ…")
                        found = det.detect(p.bgr)
                        if redetect and p.regions:
                            found = [b for b in found if max([box_inter(b, r["box"]) / max(1, (b[2] - b[0]) * (b[3] - b[1])) for r in p.regions]) < 0.4]
                        p.regions = p.regions + [{"box": b, "ebox": list(b), "src": "", "dst": ""} for b in found] if redetect else \
                            [{"box": b, "ebox": list(b), "src": "", "dst": ""} for b in found]
                    elif not only_missing:
                        _reset_for_stages(p, sg)
                    q1.put((n, p))
                except Exception as ex:  # noqa
                    finish(p, ex, tag)
        finally:
            q1.put(None)

    def s_ocr():
        try:
            while True:
                it = q1.get()
                if it is None:
                    break
                n, p = it
                if cancelled():
                    continue
                tag = "[%d/%d] %s: " % (n, total, p.name)
                try:
                    lang = (None if sl == "auto" else sl) or p.lang or st["lang"]
                    for k, r in enumerate(p.regions if "ocr" in sg else []):
                        if r["src"]:
                            continue
                        say(tag + "OCR vùng %d/%d…" % (k + 1, len(p.regions)))
                        r["src"], got = ocr_region(ocr, p, r, lang)
                        r["src"] = clean_ocr_text(r["src"])
                        if lang is None and got and r["src"]:
                            lang = p.lang = st["lang"] = got
                    q2.put((n, p))
                except Exception as ex:  # noqa
                    finish(p, ex, tag)
        finally:
            q2.put(None)

    def s_trans():
        while True:
            it = q2.get()
            if it is None:
                break
            n, p = it
            if cancelled():
                continue
            tag = "[%d/%d] %s: " % (n, total, p.name)
            try:
                idx = [k for k, r in enumerate(p.regions) if r["src"] and not r["dst"]] if "translate" in sg else []
                if "translate" in sg and hasattr(tr, "translate_contextual_many"):
                    chapter_key = _translation_context_key(p)
                    history = context_by_chapter.setdefault(chapter_key, [])
                    source_indices = reading_order(p, p.lang or st["lang"])  # thu tu doc theo ngon ngu (manga Nhat: phai -> trai)
                    if idx:
                        say(tag + "đang dịch %d vùng theo nhóm ngữ cảnh…" % len(idx))
                    missing = set(idx)
                    # Chia nhom theo thu tu DOC (khong phai thu tu vung trong giao dien).
                    for start in range(0, len(source_indices), tr.CONTEXT_GROUP_SIZE):
                        group_indices = source_indices[start:start + tr.CONTEXT_GROUP_SIZE]
                        group_texts = [p.regions[k]["src"] for k in group_indices]
                        pending = any(k in missing for k in group_indices)
                        if pending:
                            translated_group = tr.translate_contextual_many(group_texts, tl, "auto", context=history)
                            if len(translated_group) != len(group_indices):
                                raise RuntimeError("Context translation trả về sai số vùng OCR.")
                            for k, d in zip(group_indices, translated_group):
                                if k in missing:
                                    p.regions[k]["dst"] = norm_text(d)
                        _append_context(history, group_texts)
                    context_by_chapter[chapter_key] = history
                elif idx:
                    say(tag + "đang dịch %d vùng…" % len(idx))
                    for k, d in zip(idx, tr.translate_many([p.regions[k]["src"] for k in idx], tl, "auto", page=p)):
                        p.regions[k]["dst"] = norm_text(d)
                elif "translate" in sg:
                    # Engine khong ho tro contextual API: van cap nhat history khong duoc su dung.
                    pass
                if "render" in sg:
                    render_page(p, font)
                finish(p)
            except Exception as ex:  # noqa
                finish(p, ex, tag)

    ths = [threading.Thread(target=f, daemon=True) for f in (s_detect, s_ocr, s_trans)]
    for t in ths:
        t.start()
    for t in ths:
        t.join()
    return errs


def run_pages(pages, cfg, eng, only_missing=False, say=print, redetect=False, tick=None, cancelled=None, stages=None):
    """Pha 1: tim vung + OCR cho moi trang. Pha 2: dich + ve lai. Tra ve danh sach loi."""
    tick = tick or (lambda d, t: None)
    cancelled = cancelled or (lambda: False)
    total = len(pages) * 2
    eng.say = say
    tl, sl = cfg["target"], cfg["source"]
    sg = _stage_set(stages)
    if cfg["tr"]["engine"] in ("google", "edge", "gcloud"):  # dich online: chay song song OCR (GPU) va dich/ve (CPU)
        return run_pipeline(pages, cfg, eng, only_missing, say, redetect, tick, cancelled, sg)
    det = eng.detector(cfg) if _can_detect(sg, redetect) else None
    ocr = eng.ocr(cfg) if "ocr" in sg else None
    font, errs, ok = (find_font(cfg) if "render" in sg else None), [], []
    for n, p in enumerate(pages, 1):
        if cancelled():
            return errs
        tag = "[%d/%d] %s: " % (n, len(pages), p.name)
        try:
            if (not p.regions or redetect) and _can_detect(sg, redetect):
                say(tag + "đang tìm vùng chữ (lần đầu sẽ tải model, hơi lâu)…")
                found = det.detect(p.bgr)
                if redetect and p.regions:
                    found = [b for b in found if max([box_inter(b, r["box"]) / max(1, (b[2] - b[0]) * (b[3] - b[1])) for r in p.regions]) < 0.4]
                p.regions = p.regions + [{"box": b, "ebox": list(b), "src": "", "dst": ""} for b in found] if redetect else \
                    [{"box": b, "ebox": list(b), "src": "", "dst": ""} for b in found]
            elif not only_missing:
                _reset_for_stages(p, sg)
            lang = (None if sl == "auto" else sl) or p.lang
            for k, r in enumerate(p.regions if "ocr" in sg else []):
                if r["src"]:
                    continue
                say(tag + "OCR vùng %d/%d…" % (k + 1, len(p.regions)))
                r["src"], got = ocr_region(ocr, p, r, lang)
                if lang is None and got and r["src"]:
                    lang = p.lang = got
            ok.append(p)
        except Exception as ex:  # noqa
            errs.append("%s: %s" % (p.name, ex))
            say(tag + "lỗi: %s" % ex)
        tick(n, total)
    if cfg["ocr"]["engine"] == "gguf" and cfg["tr"]["engine"] == "gguf":
        LLAMA.stop("ocr")  # nhuong VRAM cho model dich
    if not ok:
        return errs
    try:
        tr = eng.translator(cfg) if "translate" in sg else None
    except Exception as ex:  # noqa
        return errs + [str(ex)]
    for n, p in enumerate(ok, 1):
        if cancelled():
            return errs
        tag = "[%d/%d] %s: " % (n, len(ok), p.name)
        try:
            idx = [k for k, r in enumerate(p.regions) if r["src"] and not r["dst"]] if "translate" in sg else []
            if idx:
                say(tag + "đang dịch %d vùng…" % len(idx))
                res = tr.translate_many([p.regions[k]["src"] for k in idx], tl, (p.lang or "auto") if cfg["tr"]["engine"] == "hf" else "auto", page=p)
                for k, d in zip(idx, res):
                    p.regions[k]["dst"] = norm_text(d)
            if "render" in sg:
                render_page(p, font)
        except Exception as ex:  # noqa
            errs.append("%s: %s" % (p.name, ex))
            say(tag + "lỗi: %s" % ex)
        tick(len(pages) + n, total)
    return errs
