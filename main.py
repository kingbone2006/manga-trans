# -*- coding: utf-8 -*-
"""MangaTrans - giao dien kieu Koharu (web UI trong cua so rieng). Chay: python main.py"""
import os, io, re, sys, json, time, zipfile, threading, traceback, webbrowser, urllib.parse, struct
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from PIL import Image
import core

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "output")
ST = {"cfg": core.load_settings(), "pages": {}, "order": [], "eng": core.Engines()}
core.apply_typeset(ST["cfg"])
JOB = {"busy": False, "msg": "", "error": "", "done": 0, "total": 0, "cancel": False, "stopped": False}
# Dong bo chuyen engine voi cac request dich le (retranslate/test) va khoi tao job.
ENGINE_SWITCH_LOCK = threading.RLock()
RECENT_FILE = os.path.join(HERE, "recent_projects.json")

def load_recent_projects():
    try:
        with open(RECENT_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, list):
            return [x for x in data[:30] if isinstance(x, dict) and isinstance(x.get("name"), str)]
    except Exception:  # noqa
        pass
    return []

RECENT_PROJECTS = load_recent_projects()

def save_recent_projects(items):
    clean = [x for x in items[:30] if isinstance(x, dict) and isinstance(x.get("name"), str)]
    tmp = RECENT_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(clean, f, ensure_ascii=False, indent=2)
    os.replace(tmp, RECENT_FILE)
    RECENT_PROJECTS[:] = clean

core.SAY = lambda msg: JOB.update(msg=msg)


def log_error(msg):
    try:
        with open(os.path.join(HERE, "error.log"), "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + msg + "\n")
    except Exception:  # noqa
        pass


def png_bytes(img, thumb=False):
    b = io.BytesIO()
    if thumb:
        img = img.copy()
        img.thumbnail((200, 300))
        img.convert("RGB").save(b, "JPEG", quality=80)
    else:
        img.save(b, "PNG")
    return b.getvalue()


def start_job(ids, only, redetect=False, export_after=False, stages=None):
    with ENGINE_SWITCH_LOCK:
        if JOB["busy"]:
            raise RuntimeError("Đang chạy tác vụ khác, đợi xong đã")
        pages = [ST["pages"][i] for i in ids if i in ST["pages"]]
        cfg = json.loads(json.dumps(ST["cfg"]))
        JOB.update(busy=True, error="", msg="Bắt đầu…", done=0, total=len(pages) * 2, cancel=False, stopped=False)

    def say(m):
        JOB["msg"] = m

    def tick(d, t):
        JOB["done"], JOB["total"] = d, t

    def work():
        try:
            errs = core.run_pages(pages, cfg, ST["eng"], only, say, redetect, tick, lambda: JOB["cancel"], stages)
            JOB["error"] = "\n".join(errs[:8]) + ("\n… và %d lỗi khác" % (len(errs) - 8) if len(errs) > 8 else "")
            if JOB["cancel"]:
                JOB["stopped"], JOB["msg"] = True, "Đã dừng (các trang đã xong vẫn được giữ)."
            else:
                JOB["msg"] = "Xong %d trang." % len(pages) if not errs else "Xong, có %d lỗi." % len(errs)
            if export_after:
                r = export_pages([p.id for p in pages if p.result is not None])
                JOB["msg"] += " Đã xuất %d ảnh vào %s" % (r["n"], r["dir"])
            JOB["done"] = JOB["total"]
        except Exception as e:  # noqa
            JOB["error"] = str(e)
            JOB["msg"] = "Lỗi."
            log_error(traceback.format_exc())
        finally:
            JOB["busy"] = False
    threading.Thread(target=work, daemon=True).start()


def start_rerender(ids):
    """Ve lai cac trang da dich bang font hien tai (sau khi doi font)."""
    if JOB["busy"]:
        raise RuntimeError("Đang chạy tác vụ khác, đợi xong đã")
    ids = [i for i in ids if i in ST["pages"] and ST["pages"][i].result is not None]
    JOB.update(busy=True, error="", msg="Đang vẽ lại bằng font mới…", done=0, total=len(ids), cancel=False, stopped=False)

    def work():
        try:
            font = core.find_font(ST["cfg"])
            for n, i in enumerate(ids, 1):
                core.render_page(ST["pages"][i], font)
                JOB["done"] = n
            JOB["msg"] = "Đã vẽ lại %d trang." % len(ids)
        except Exception as e:  # noqa
            JOB["error"], JOB["msg"] = str(e), "Lỗi."
            log_error(traceback.format_exc())
        finally:
            JOB["busy"] = False
    threading.Thread(target=work, daemon=True).start()


def start_lama_download(what="seg"):
    """Tai san model xoa chu LaMa (manga) ~200MB de lan chay dau khong phai cho."""
    if JOB["busy"]:
        raise RuntimeError("Đang chạy tác vụ khác, đợi xong đã")
    JOB.update(busy=True, error="", msg="Đang chuẩn bị tải model xoá chữ LaMa…", done=0, total=0, cancel=False, stopped=False)

    def work():
        try:
            say = lambda mm: JOB.update(msg=mm)  # noqa
            if what in ("seg", "both"):
                core.TextSeg._bad = False
                core.TextSeg.download(say)
            if what in ("lama", "both"):
                core.Lama._bad = False
                core.Lama.download(say)
        except Exception as e:  # noqa
            JOB["error"], JOB["msg"] = str(e), "Lỗi tải model LaMa."
            log_error(traceback.format_exc())
        finally:
            JOB["busy"] = False
    threading.Thread(target=work, daemon=True).start()


def start_ocr_download(preset):
    """Tai cap model thi giac GGUF + mmproj da chon va tu chon lam engine OCR."""
    if JOB["busy"]:
        raise RuntimeError("Đang chạy tác vụ khác, đợi xong đã")
    JOB.update(busy=True, error="", msg="Đang chuẩn bị tải model OCR…", done=0, total=0, cancel=False, stopped=False)

    def work():
        try:
            gguf, mmproj, repo = core.download_ocr_model(preset, lambda m: JOB.update(msg=m))
            ST["cfg"]["ocr"].update(engine="gguf", gguf_path=gguf, gguf_mmproj=mmproj, gguf_preset=preset, prompt="")
            core.save_settings(ST["cfg"])
            JOB["msg"] = "Đã tải %s và chọn làm model OCR (chạy GPU qua llama.cpp)." % repo
            if not core.LLAMA.exe(ST["cfg"]):
                JOB["msg"] += " Lần Chạy đầu app sẽ tự tải llama.cpp (~40MB)."
        except Exception as e:  # noqa
            JOB["error"], JOB["msg"] = str(e), "Lỗi tải model OCR."
            log_error(traceback.format_exc())
        finally:
            JOB["busy"] = False
    threading.Thread(target=work, daemon=True).start()


def enable_gpu_and_restart():
    """Chay enable_gpu.bat (cai PyTorch CUDA) trong cua so moi roi tu thoat de nha file torch dang bi khoa."""
    bat = os.path.join(HERE, "enable_gpu.bat")
    if os.name != "nt" or not os.path.exists(bat):
        raise RuntimeError("Chỉ hỗ trợ Windows có file enable_gpu.bat")
    import subprocess
    subprocess.Popen(["cmd", "/c", "start", "MangaTrans GPU", "cmd", "/c", bat], cwd=HERE)
    threading.Timer(1.5, lambda: os._exit(0)).start()


def safe_parts(path):
    return [re.sub(r'[<>:"|?*]', "_", x) for x in re.split(r"[\\/]+", path or "") if x not in ("", ".", "..")]


def export_pages(ids):
    os.makedirs(OUT, exist_ok=True)
    n = 0
    for i in ids:
        p = ST["pages"].get(i)
        if p and p.result is not None:
            d = os.path.join(OUT, *safe_parts(p.root), *safe_parts(os.path.dirname(p.rel)))
            os.makedirs(d, exist_ok=True)
            base = os.path.splitext(p.name)[0]
            p.result.save(os.path.join(d, "%s_%s.png" % (base, ST["cfg"]["target"])))
            n += 1
    if n and os.name == "nt":
        try:
            os.startfile(OUT)  # noqa
        except Exception:  # noqa
            pass
    return {"n": n, "dir": OUT}


def _safe_export_name(value, fallback="MangaTrans"):
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", str(value or "")).strip(" ._")
    return (name[:100] or fallback)


def _unique_path(path):
    if not os.path.exists(path):
        return path
    folder, filename = os.path.split(path)
    stem, ext = os.path.splitext(filename)
    for n in range(2, 10000):
        candidate = os.path.join(folder, "%s_%d%s" % (stem, n, ext))
        if not os.path.exists(candidate):
            return candidate
    raise RuntimeError("Không thể tạo tên file xuất không trùng.")


def _page_export_image(page):
    # Export kết quả typeset nếu đã có; nếu chưa dịch thì vẫn cho phép xuất ảnh gốc.
    return (page.result.copy() if page.result is not None else page.orig).convert("RGB")


def _write_flattened_psd(image, path):
    """Ghi PSD RGB 8-bit, flattened, dùng merged composite image data chuẩn PSD."""
    image = image.convert("RGB")
    width, height = image.size
    if width < 1 or height < 1 or width > 30000 or height > 30000:
        raise ValueError("PSD hỗ trợ kích thước mỗi chiều từ 1 đến 30.000 pixel.")
    pixels = image.tobytes()
    with open(path, "wb") as f:
        f.write(b"8BPS")                         # signature
        f.write(struct.pack(">H", 1))            # PSD version 1
        f.write(b"\0" * 6)                       # reserved
        f.write(struct.pack(">HIIHH", 3, height, width, 8, 3))  # RGB, 8-bit
        f.write(struct.pack(">I", 0))            # color mode data length
        f.write(struct.pack(">I", 0))            # image resources length
        f.write(struct.pack(">I", 0))            # layer and mask info length
        f.write(struct.pack(">H", 0))            # compression: raw
        view = memoryview(pixels)
        f.write(view[0::3].tobytes())          # red plane
        f.write(view[1::3].tobytes())          # green plane
        f.write(view[2::3].tobytes())          # blue plane


def export_image_files(ids, fmt, folder="", path="", project_name="MangaTrans"):
    fmt = str(fmt or "").lower().strip()
    if fmt not in ("png", "jpeg", "webp", "psd", "pdf"):
        raise ValueError("Định dạng xuất ảnh không được hỗ trợ.")
    pages = []
    seen = set()
    for value in ids or []:
        try:
            page_id = int(value)
        except (TypeError, ValueError):
            continue
        if page_id in ST["pages"] and page_id not in seen:
            pages.append((page_id, ST["pages"][page_id]))
            seen.add(page_id)
    if not pages:
        raise ValueError("Không có trang hợp lệ để xuất.")

    images = [_page_export_image(page) for _, page in pages]
    base_name = _safe_export_name(project_name)
    files = []
    if fmt == "pdf":
        if not path:
            raise ValueError("Chưa chọn nơi lưu file PDF.")
        if not path.lower().endswith(".pdf"):
            path += ".pdf"
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        images[0].save(path, "PDF", save_all=True, append_images=images[1:], resolution=150.0)
        files.append(path)
    else:
        if not folder or not os.path.isdir(folder):
            raise ValueError("Chưa chọn thư mục lưu ảnh hợp lệ.")
        ext = "jpg" if fmt == "jpeg" else fmt
        for index, ((_, page), image) in enumerate(zip(pages, images), 1):
            page_base = _safe_export_name(os.path.splitext(page.name)[0], "page")
            filename = "%03d_%s.%s" % (index, page_base, ext)
            output = _unique_path(os.path.join(folder, filename))
            if fmt == "png":
                image.save(output, "PNG", optimize=True)
            elif fmt == "jpeg":
                image.save(output, "JPEG", quality=95, optimize=True, progressive=True)
            elif fmt == "webp":
                image.save(output, "WEBP", quality=95, method=5)
            elif fmt == "psd":
                _write_flattened_psd(image, output)
            files.append(output)

    if files and os.name == "nt":
        try:
            os.startfile(os.path.dirname(files[0]))  # noqa
        except Exception:  # noqa
            pass
    return {"n": len(pages), "files": files, "dir": os.path.dirname(files[0]), "format": fmt}


def _text_rows(page, mode, regions=None):
    rows = []
    source_regions = page.regions if regions is None else regions
    for index, region in enumerate(source_regions or [], 1):
        src = str(region.get("src", "") or "").strip()
        dst = str(region.get("dst", "") or "").strip()
        if mode == "raw" and src:
            rows.append((index, src, ""))
        elif mode == "translated" and dst:
            rows.append((index, "", dst))
        elif mode == "bilingual" and (src or dst):
            rows.append((index, src, dst))
    return rows


def _text_document_data(page, mode, regions=None):
    labels = {"raw": "Raw Text", "translated": "Translated Text", "bilingual": "Bilingual"}
    if mode not in labels:
        raise ValueError("Chế độ xuất văn bản không hợp lệ.")
    rows = _text_rows(page, mode, regions)
    if not rows:
        raise ValueError("Trang này chưa có văn bản OCR hoặc bản dịch tương ứng để xuất.")
    return labels[mode], rows


def _export_text_txt(page, mode, rows, path, title):
    lines = ["MangaTrans - %s" % title, "Trang: %s" % page.name, ""]
    if mode == "raw":
        lines.extend("%02d. %s" % (i, src) for i, src, _ in rows)
    elif mode == "translated":
        lines.extend("%02d. %s" % (i, dst) for i, _, dst in rows)
    else:
        for i, src, dst in rows:
            lines.extend(("%02d." % i, "RAW: %s" % (src or "—"), "VI:  %s" % (dst or "—"), ""))
    with open(path, "w", encoding="utf-8-sig", newline="\n") as f:
        f.write("\n".join(lines).rstrip() + "\n")


def _export_text_docx(page, mode, rows, path, title):
    try:
        from docx import Document
        from docx.shared import Pt
    except ImportError as e:
        raise RuntimeError("Thiếu python-docx. Hãy chạy run.bat để cài requirements.txt.") from e
    doc = Document()
    doc.core_properties.title = "%s - %s" % (title, page.name)
    doc.add_heading("MangaTrans - %s" % title, 0)
    meta = doc.add_paragraph("Trang: %s" % page.name)
    if meta.runs:
        meta.runs[0].italic = True
    if mode == "bilingual":
        table = doc.add_table(rows=1, cols=2)
        table.style = "Table Grid"
        table.rows[0].cells[0].text = "Raw text"
        table.rows[0].cells[1].text = "Bản dịch tiếng Việt"
        for index, src, dst in rows:
            cells = table.add_row().cells
            cells[0].text = "%02d. %s" % (index, src or "—")
            cells[1].text = "%02d. %s" % (index, dst or "—")
    else:
        for index, src, dst in rows:
            para = doc.add_paragraph(style="List Number")
            para.add_run(src if mode == "raw" else dst)
    for paragraph in doc.paragraphs:
        for run in paragraph.runs:
            run.font.size = Pt(10.5)
    doc.save(path)


def _pdf_font_setup():
    try:
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.ttfonts import TTFont
        from reportlab.pdfbase.cidfonts import UnicodeCIDFont
    except ImportError as e:
        raise RuntimeError("Thiếu reportlab. Hãy chạy run.bat để cài requirements.txt.") from e

    names = set(pdfmetrics.getRegisteredFontNames())
    latin_path = next((p for p in (
        os.path.join(HERE, "fonts", "Itim-Regular.ttf"),
        os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts", "arial.ttf"),
        os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts", "tahoma.ttf"),
    ) if os.path.isfile(p)), None)
    if latin_path and "MangaTransLatin" not in names:
        pdfmetrics.registerFont(TTFont("MangaTransLatin", latin_path))
    elif not latin_path:
        raise RuntimeError("Không tìm thấy font TrueType hỗ trợ tiếng Việt để tạo PDF.")

    for font_name in ("HeiseiMin-W3", "HYSMyeongJo-Medium", "STSong-Light"):
        if font_name not in names:
            pdfmetrics.registerFont(UnicodeCIDFont(font_name))
    return pdfmetrics


def _pdf_markup(value, source_language="auto"):
    """Tách font cho Latin/Vietnamese, Japanese, Chinese và Hangul."""
    from xml.sax.saxutils import escape
    text = str(value or "")
    source_language = str(source_language or "auto").lower()
    has_kana = any(0x3040 <= ord(ch) <= 0x30FF for ch in text)
    chunks, current, font = [], [], None
    for char in text:
        cp = ord(char)
        if 0xAC00 <= cp <= 0xD7AF or 0x1100 <= cp <= 0x11FF:
            selected = "HYSMyeongJo-Medium"
        elif 0x3040 <= cp <= 0x30FF:
            selected = "HeiseiMin-W3"
        elif (0x3400 <= cp <= 0x9FFF) or (0xF900 <= cp <= 0xFAFF):
            selected = "HeiseiMin-W3" if source_language == "ja" or has_kana else "STSong-Light"
        else:
            selected = "MangaTransLatin"
        if selected != font and current:
            chunks.append('<font name="%s">%s</font>' % (font, escape("".join(current)).replace("\n", "<br/>")))
            current = []
        font = selected
        current.append(char)
    if current:
        chunks.append('<font name="%s">%s</font>' % (font, escape("".join(current)).replace("\n", "<br/>")))
    return "".join(chunks)


def _export_text_pdf(page, mode, rows, path, title):
    try:
        from reportlab.lib import colors
        from reportlab.lib.enums import TA_CENTER
        from reportlab.lib.pagesizes import A4
        from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
        from reportlab.lib.units import mm
        from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, KeepTogether
    except ImportError as e:
        raise RuntimeError("Thiếu reportlab. Hãy chạy run.bat để cài requirements.txt.") from e
    _pdf_font_setup()
    styles = getSampleStyleSheet()
    heading = ParagraphStyle("MangaHeading", parent=styles["Title"], fontName="MangaTransLatin", fontSize=18, leading=23, alignment=TA_CENTER, spaceAfter=8)
    body = ParagraphStyle("MangaBody", parent=styles["BodyText"], fontName="MangaTransLatin", fontSize=10, leading=15, spaceAfter=4)
    small = ParagraphStyle("MangaSmall", parent=body, fontSize=8, textColor=colors.grey, spaceAfter=10)
    header = ParagraphStyle("MangaTableHeader", parent=body, fontName="MangaTransLatin", fontSize=9)
    source_language = page.lang or ST["cfg"].get("source", "auto")
    story = [Paragraph(_pdf_markup("MangaTrans - " + title, source_language), heading),
             Paragraph(_pdf_markup("Trang: " + page.name, source_language), small)]
    if mode == "bilingual":
        data = [[Paragraph("Raw text", header), Paragraph("Bản dịch tiếng Việt", header)]]
        for index, src, dst in rows:
            data.append([Paragraph(_pdf_markup("%02d. %s" % (index, src or "—"), source_language), body),
                         Paragraph(_pdf_markup("%02d. %s" % (index, dst or "—"), source_language), body)])
        table = Table(data, colWidths=[(A4[0] - 40 * mm) / 2] * 2, repeatRows=1, hAlign="LEFT")
        table.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#f8e8ed")),
            ("TEXTCOLOR", (0, 0), (-1, 0), colors.HexColor("#8b3150")),
            ("GRID", (0, 0), (-1, -1), 0.35, colors.HexColor("#e7d6dc")),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("LEFTPADDING", (0, 0), (-1, -1), 7),
            ("RIGHTPADDING", (0, 0), (-1, -1), 7),
            ("TOPPADDING", (0, 0), (-1, -1), 6),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
        ]))
        story.extend([Spacer(1, 4 * mm), table])
    else:
        for index, src, dst in rows:
            text = src if mode == "raw" else dst
            story.append(KeepTogether([Paragraph(_pdf_markup("%02d. %s" % (index, text), source_language), body), Spacer(1, 1.5 * mm)]))
    doc = SimpleDocTemplate(path, pagesize=A4, rightMargin=20 * mm, leftMargin=20 * mm,
                            topMargin=18 * mm, bottomMargin=18 * mm, title="MangaTrans - " + title)
    doc.build(story)


def export_page_text(page_id, mode, fmt, path, regions=None):
    try:
        page_id = int(page_id)
    except (TypeError, ValueError):
        raise ValueError("Mã trang không hợp lệ.")
    page = ST["pages"].get(page_id)
    if page is None:
        raise ValueError("Không tìm thấy trang cần xuất.")
    mode = str(mode or "").lower().strip()
    fmt = str(fmt or "").lower().strip()
    if fmt not in ("txt", "docx", "pdf"):
        raise ValueError("Định dạng văn bản chỉ hỗ trợ TXT, DOCX hoặc PDF.")
    safe_regions = None
    if regions is not None:
        if not isinstance(regions, list):
            raise ValueError("Danh sách vùng chữ không hợp lệ.")
        safe_regions = []
        for region in regions:
            if isinstance(region, dict):
                safe_regions.append({"src": str(region.get("src", "") or ""),
                                     "dst": str(region.get("dst", "") or "")})
    title, rows = _text_document_data(page, mode, safe_regions)
    if not path:
        raise ValueError("Chưa chọn đường dẫn lưu file.")
    if not path.lower().endswith("." + fmt):
        path += "." + fmt
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    if fmt == "txt":
        _export_text_txt(page, mode, rows, path, title)
    elif fmt == "docx":
        _export_text_docx(page, mode, rows, path, title)
    else:
        _export_text_pdf(page, mode, rows, path, title)
    return {"ok": True, "path": path, "format": fmt, "mode": mode, "rows": len(rows)}


def _collect_all_text_pages(mode):
    """Collect OCR/translation rows for every page in workspace order."""
    mode = str(mode or "").lower().strip()
    labels = {"raw": "Raw Text", "translated": "Translated Text", "bilingual": "Bilingual"}
    if mode not in labels:
        raise ValueError("Chế độ xuất văn bản không hợp lệ.")

    collected = []
    for page_number, page_id in enumerate(list(ST.get("order", [])), 1):
        page = ST["pages"].get(page_id)
        if page is None:
            continue
        rows = _text_rows(page, mode)
        if rows:
            collected.append({"number": page_number, "page": page, "rows": rows})

    if not collected:
        messages = {
            "raw": "Workspace chưa có văn bản OCR gốc để xuất.",
            "translated": "Workspace chưa có bản dịch để xuất.",
            "bilingual": "Workspace chưa có nội dung OCR hoặc bản dịch để xuất.",
        }
        raise ValueError(messages[mode])
    return labels[mode], collected


def _export_all_text_txt(mode, bundles, path, title):
    lines = ["MangaTrans - %s" % title,
             "Số trang có nội dung: %d" % len(bundles), ""]
    for bundle in bundles:
        page = bundle["page"]
        lines.extend(("=" * 64,
                      "Trang %03d: %s" % (bundle["number"], page.name), ""))
        rows = bundle["rows"]
        if mode == "raw":
            lines.extend("%02d. %s" % (i, src) for i, src, _ in rows)
        elif mode == "translated":
            lines.extend("%02d. %s" % (i, dst) for i, _, dst in rows)
        else:
            for i, src, dst in rows:
                lines.extend(("%02d." % i,
                              "RAW: %s" % (src or "—"),
                              "VI:  %s" % (dst or "—"), ""))
        lines.append("")
    with open(path, "w", encoding="utf-8-sig", newline="\n") as f:
        f.write("\n".join(lines).rstrip() + "\n")


def _export_all_text_docx(mode, bundles, path, title):
    try:
        from docx import Document
        from docx.shared import Pt
    except ImportError as e:
        raise RuntimeError("Thiếu python-docx. Hãy chạy run.bat để cài requirements.txt.") from e

    doc = Document()
    doc.core_properties.title = "MangaTrans - %s" % title
    doc.add_heading("MangaTrans - %s" % title, 0)
    doc.add_paragraph("Số trang có nội dung: %d" % len(bundles))

    for bundle in bundles:
        page = bundle["page"]
        doc.add_heading("Trang %03d - %s" % (bundle["number"], page.name), 1)
        rows = bundle["rows"]
        if mode == "bilingual":
            table = doc.add_table(rows=1, cols=2)
            table.style = "Table Grid"
            table.rows[0].cells[0].text = "Raw text"
            table.rows[0].cells[1].text = "Bản dịch tiếng Việt"
            for index, src, dst in rows:
                cells = table.add_row().cells
                cells[0].text = "%02d. %s" % (index, src or "—")
                cells[1].text = "%02d. %s" % (index, dst or "—")
        else:
            for index, src, dst in rows:
                para = doc.add_paragraph(style="List Number")
                para.add_run(src if mode == "raw" else dst)
        doc.add_paragraph("")

    for paragraph in doc.paragraphs:
        for run in paragraph.runs:
            if run.font.size is None:
                run.font.size = Pt(10.5)
    doc.save(path)


def _export_all_text_pdf(mode, bundles, path, title):
    try:
        from reportlab.lib import colors
        from reportlab.lib.enums import TA_CENTER
        from reportlab.lib.pagesizes import A4
        from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
        from reportlab.lib.units import mm
        from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, KeepTogether
    except ImportError as e:
        raise RuntimeError("Thiếu reportlab. Hãy chạy run.bat để cài requirements.txt.") from e

    _pdf_font_setup()
    styles = getSampleStyleSheet()
    heading = ParagraphStyle("MangaAllHeading", parent=styles["Title"], fontName="MangaTransLatin",
                             fontSize=18, leading=23, alignment=TA_CENTER, spaceAfter=8)
    page_heading = ParagraphStyle("MangaAllPageHeading", parent=styles["Heading2"],
                                  fontName="MangaTransLatin", fontSize=12, leading=16,
                                  spaceBefore=5 * mm, spaceAfter=3 * mm)
    body = ParagraphStyle("MangaAllBody", parent=styles["BodyText"], fontName="MangaTransLatin",
                          fontSize=9.5, leading=14, spaceAfter=3)
    header = ParagraphStyle("MangaAllTableHeader", parent=body, fontSize=9)
    story = [Paragraph(_pdf_markup("MangaTrans - " + title), heading),
             Paragraph("Số trang có nội dung: %d" % len(bundles), body), Spacer(1, 3 * mm)]

    for bundle in bundles:
        page = bundle["page"]
        source_language = page.lang or ST["cfg"].get("source", "auto")
        story.append(Paragraph(_pdf_markup("Trang %03d - %s" % (bundle["number"], page.name),
                                           source_language), page_heading))
        rows = bundle["rows"]
        if mode == "bilingual":
            data = [[Paragraph("Raw text", header), Paragraph("Bản dịch tiếng Việt", header)]]
            for index, src, dst in rows:
                data.append([
                    Paragraph(_pdf_markup("%02d. %s" % (index, src or "—"), source_language), body),
                    Paragraph(_pdf_markup("%02d. %s" % (index, dst or "—"), source_language), body),
                ])
            table = Table(data, colWidths=[(A4[0] - 40 * mm) / 2] * 2,
                          repeatRows=1, hAlign="LEFT")
            table.setStyle(TableStyle([
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#f8e8ed")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.HexColor("#8b3150")),
                ("GRID", (0, 0), (-1, -1), 0.35, colors.HexColor("#e7d6dc")),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LEFTPADDING", (0, 0), (-1, -1), 7),
                ("RIGHTPADDING", (0, 0), (-1, -1), 7),
                ("TOPPADDING", (0, 0), (-1, -1), 6),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
            ]))
            story.extend([table, Spacer(1, 3 * mm)])
        else:
            for index, src, dst in rows:
                text = src if mode == "raw" else dst
                story.append(KeepTogether([
                    Paragraph(_pdf_markup("%02d. %s" % (index, text), source_language), body),
                    Spacer(1, 1 * mm),
                ]))

    doc = SimpleDocTemplate(path, pagesize=A4, rightMargin=20 * mm, leftMargin=20 * mm,
                            topMargin=18 * mm, bottomMargin=18 * mm,
                            title="MangaTrans - " + title)
    doc.build(story)


def export_all_text(mode, fmt, path):
    mode = str(mode or "").lower().strip()
    fmt = str(fmt or "").lower().strip()
    if fmt not in ("txt", "docx", "pdf"):
        raise ValueError("Định dạng văn bản chỉ hỗ trợ TXT, DOCX hoặc PDF.")
    title, bundles = _collect_all_text_pages(mode)
    if not path:
        raise ValueError("Chưa chọn đường dẫn lưu file.")
    if not str(path).lower().endswith("." + fmt):
        path = str(path) + "." + fmt
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)

    if fmt == "txt":
        _export_all_text_txt(mode, bundles, path, title)
    elif fmt == "docx":
        _export_all_text_docx(mode, bundles, path, title)
    else:
        _export_all_text_pdf(mode, bundles, path, title)

    return {
        "ok": True,
        "path": path,
        "format": fmt,
        "mode": mode,
        "pages": len(bundles),
        "rows": sum(len(bundle["rows"]) for bundle in bundles),
    }


def _pick_export_directory():
    import tkinter as tk
    from tkinter import filedialog
    root = tk.Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    try:
        return filedialog.askdirectory(title="Chọn thư mục lưu ảnh xuất")
    finally:
        root.destroy()


def _save_dialog(default_name, ext, title):
    import tkinter as tk
    from tkinter import filedialog
    types = {"txt": ("Text UTF-8", "*.txt"), "docx": ("Microsoft Word", "*.docx"), "pdf": ("PDF", "*.pdf")}
    if ext not in types:
        raise ValueError("Định dạng hộp thoại lưu không hợp lệ.")
    root = tk.Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    try:
        label, pattern = types[ext]
        return filedialog.asksaveasfilename(title=title or "Lưu file xuất", initialfile=default_name,
                                            defaultextension="." + ext, filetypes=[(label, pattern), ("Tất cả file", "*.*")])
    finally:
        root.destroy()


def start_download(backend):
    if JOB["busy"]:
        raise RuntimeError("Đang chạy tác vụ khác, đợi xong đã")
    JOB.update(busy=True, error="", msg="Đang lấy thông tin llama.cpp…")

    def work():
        try:
            tag = core.download_llama(backend, lambda m: JOB.update(msg=m))
            JOB["msg"] = "Đã cài llama.cpp %s (%s)." % (tag, backend)
        except Exception as e:  # noqa
            JOB["error"], JOB["msg"] = "Tải llama.cpp lỗi: %s" % e, "Lỗi."
            log_error(traceback.format_exc())
        finally:
            JOB["busy"] = False
    threading.Thread(target=work, daemon=True).start()


def test_translator():
    cfg = ST["cfg"]
    tr = ST["eng"].translator(cfg)
    if hasattr(tr, "diagnose"):
        return tr.diagnose()
    out = "OK  %s -> %s" % ("Hello, how are you?", tr.translate("Hello, how are you?", cfg["target"], "en"))
    return out + ("\n" + tr.report() if hasattr(tr, "report") else "")


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def send(self, code, body, ctype="application/json", extra=None):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False)
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype + ("; charset=utf-8" if ctype.startswith("text") or ctype == "application/json" else ""))
        self.send_header("Content-Length", str(len(body)))
        if "Cache-Control" not in (extra or {}):
            self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def body(self):
        # Cache the body because route handlers may read it after the request has
        # already been drained. Every request gets its own handler instance.
        if self._cached_request_body is None:
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except (TypeError, ValueError):
                n = 0
            self._cached_request_body = self.rfile.read(n) if n > 0 else b""
        return self._cached_request_body

    def handle_any(self, method):
        # BaseHTTPRequestHandler may process several keep-alive requests on the
        # same instance, so reset the cached body for every new request.
        self._cached_request_body = None
        # Always consume request bodies, including requests to unknown routes.
        # Otherwise a leftover JSON body (for example b"{}") can be mistaken
        # for the method token of the next keep-alive request ("{}POST").
        if method in ("POST", "PUT", "PATCH", "DELETE"):
            self.body()
        u = urllib.parse.urlparse(self.path)
        q = {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}
        p = u.path
        try:
            if method == "GET" and p in ("/", "/index.html"):
                return self.send(200, open(os.path.join(HERE, "web", "index.html"), "rb").read(), "text/html")
            if method == "GET" and p == "/api/projects/recent":
                return self.send(200, {"projects": RECENT_PROJECTS})
            if method == "POST" and p == "/api/projects/recent":
                d = json.loads(self.body() or b"{}")
                items = d.get("projects", [])
                if not isinstance(items, list):
                    return self.send(400, {"error": "Danh sách workspace không hợp lệ."})
                save_recent_projects(items)
                return self.send(200, {"ok": True, "count": len(RECENT_PROJECTS)})
            if method == "GET" and p == "/api/state":
                return self.send(200, {"settings": ST["cfg"], "job": JOB, "targets": core.TARGETS,
                                       "pages": [ST["pages"][i].info() for i in ST["order"]]})
            if method == "GET" and p == "/api/job":
                return self.send(200, JOB)
            if method == "POST" and p == "/api/workspace/create":
                d = json.loads(self.body() or b"{}")
                name = str(d.get("name", "")).strip()
                source = str(d.get("source", "auto"))
                if not name:
                    return self.send(400, {"error": "Tên workspace không được để trống."})
                if len(name) > 100:
                    return self.send(400, {"error": "Tên workspace tối đa 100 ký tự."})
                if source not in ("auto", "ja", "ko", "zh", "en"):
                    return self.send(400, {"error": "Ngôn ngữ nguồn không hợp lệ."})
                if JOB["busy"]:
                    return self.send(409, {"error": "Đang chạy tác vụ, không thể tạo workspace mới."})
                ST["pages"].clear()
                ST["order"].clear()
                ST["cfg"]["source"] = source
                core.save_settings(ST["cfg"])
                core.apply_typeset(ST["cfg"])
                return self.send(200, {"ok": True, "settings": ST["cfg"], "pages": []})
            if method == "POST" and p == "/api/session/clear":
                if JOB["busy"]:
                    return self.send(409, {"error": "Đang chạy tác vụ, không thể tạo workspace mới."})
                ST["pages"].clear()
                ST["order"].clear()
                return self.send(200, {"ok": True})
            m = re.match(r"^/api/page/(\d+)/(\w+)$", p)
            if m:
                pg = ST["pages"].get(int(m.group(1)))
                if pg is None:
                    return self.send(404, {"error": "no page"})
                act = m.group(2)
                if method == "GET" and act == "image":
                    thumb = q.get("thumb") == "1"
                    if thumb:
                        if pg._thumb is None:
                            pg._thumb = png_bytes(pg.orig, True)
                        return self.send(200, pg._thumb, "image/jpeg", {"Cache-Control": "max-age=86400"})
                    img = pg.result if (q.get("kind") == "result" and pg.result is not None) else pg.orig
                    return self.send(200, png_bytes(img), "image/png")
                if method == "GET" and act in ("base", "rlayer"):
                    # xem truoc dong bo khi keo xoay: 'base' = trang khong ve chu cua vung i; 'rlayer' = lop chu cua vung i da xoay
                    try:
                        i = int(q.get("i", "-1"))
                        assert 0 <= i < len(pg.regions)
                    except Exception:  # noqa
                        return self.send(400, {"error": "bad region"})
                    fp = core.find_font(ST["cfg"])
                    if act == "base":
                        im = core.render_page(pg, fp, skip={i}, preview=True)
                        b = io.BytesIO()
                        im.convert("RGB").save(b, "JPEG", quality=95, subsampling=0)
                        return self.send(200, b.getvalue(), "image/jpeg")
                    try:
                        rot = float(q.get("rot", "0"))
                    except Exception:  # noqa
                        rot = 0.0
                    got = core.region_layer(pg, fp, i, rot)
                    if not got:
                        return self.send(404, {"error": "no text"})
                    layer, pos = got
                    b = io.BytesIO()
                    layer.save(b, "PNG", compress_level=1)
                    return self.send(200, b.getvalue(), "image/png", {"X-Px": str(pos[0]), "X-Py": str(pos[1])})
                if method == "POST" and act == "update":
                    d = json.loads(self.body() or b"{}")
                    H_, W_ = pg.bgr.shape[:2]
                    regs = []

                    def clamp_box(bx):
                        x1, y1, x2, y2 = [int(v) for v in bx]
                        x1, x2 = sorted((max(0, min(W_, x1)), max(0, min(W_, x2))))
                        y1, y2 = sorted((max(0, min(H_, y1)), max(0, min(H_, y2))))
                        return [x1, y1, x2, y2]
                    for r in d.get("regions", []):
                        bx = clamp_box(r["box"])
                        if bx[2] - bx[0] >= 6 and bx[3] - bx[1] >= 6:
                            nr = {"box": bx, "src": str(r.get("src", "")), "dst": str(r.get("dst", ""))}
                            try:
                                eb = clamp_box(r["ebox"])
                                nr["ebox"] = eb if (eb[2] - eb[0] >= 2 and eb[3] - eb[1] >= 2) else list(bx)
                            except Exception:  # noqa
                                nr["ebox"] = list(bx)  # vung moi ve tay: xoa chu ngay tai vung do
                            if r.get("manual"):
                                nr["manual"] = True
                            sty = core.clean_style(r.get("style"))
                            if sty:
                                nr["style"] = sty
                            regs.append(nr)
                    pg.regions = regs
                    core.render_page(pg, core.find_font(ST["cfg"]))
                    return self.send(200, pg.info())
                if method == "POST" and act == "retranslate":
                    if JOB["busy"]:
                        return self.send(409, {"error": "Đang chạy tác vụ, không thể đổi engine hoặc dịch lại lúc này."})
                    with ENGINE_SWITCH_LOCK:
                        if JOB["busy"]:
                            return self.send(409, {"error": "Đang chạy tác vụ, không thể đổi engine hoặc dịch lại lúc này."})
                        i = int(json.loads(self.body() or b"{}")["idx"])
                        r = pg.regions[i]
                        tr = ST["eng"].translator(ST["cfg"])
                        if hasattr(tr, "translate_contextual_many"):
                            order = core.reading_order(pg, getattr(pg, "lang", None))  # ngu canh theo thu tu DOC
                            pos = order.index(i) if i in order else len(order)
                            previous = [pg.regions[k]["src"] for k in order[max(0, pos - tr.CONTEXT_HISTORY_SIZE):pos]
                                        if pg.regions[k]["src"].strip() and k != i]
                            r["dst"] = tr.translate_contextual_many([r["src"]], ST["cfg"]["target"], "auto",
                                                                      context=previous, fresh=True)[0]
                        else:
                            r["dst"] = tr.translate_many([r["src"]], ST["cfg"]["target"], "auto", page=pg,
                                                         **({"fresh": True} if hasattr(tr, "cache") else {}))[0]
                        core.render_page(pg, core.find_font(ST["cfg"]))
                        return self.send(200, pg.info())
                if method == "POST" and act == "remove":
                    ST["pages"].pop(pg.id, None)
                    ST["order"].remove(pg.id)
                    return self.send(200, {"ok": True})
            if method == "POST" and p == "/api/import":
                pg = core.Page(q.get("name", "page.png"), self.body(), q.get("rel", ""), q.get("root", ""))
                ST["pages"][pg.id] = pg
                ST["order"].append(pg.id)
                return self.send(200, pg.info())
            if method == "POST" and p == "/api/settings":
                d = json.loads(self.body())
                old_engine = ST["cfg"].get("tr", {}).get("engine", "google")
                new_engine = (d.get("tr") or {}).get("engine", old_engine) if isinstance(d.get("tr", {}), dict) else old_engine
                engine_changed = new_engine != old_engine
                stale_tr_server = new_engine != "gguf" and "tr" in core.LLAMA.procs
                needs_engine_lock = engine_changed or stale_tr_server
                lock_acquired = False
                if needs_engine_lock:
                    lock_acquired = ENGINE_SWITCH_LOCK.acquire(blocking=False)
                    if not lock_acquired:
                        return self.send(409, {"error": "Đang có yêu cầu dịch sử dụng model. Đợi hoàn tất rồi hãy chuyển engine."})
                try:
                    if needs_engine_lock and JOB["busy"]:
                        return self.send(409, {"error": "Đang chạy tác vụ. Hãy đợi dịch xong rồi chuyển engine để giải phóng model an toàn."})
                    # Neu engine moi khong con la GGUF, dung rieng server dich 'tr'.
                    # Server OCR 'ocr' duoc giu nguyen, khong bi anh huong.
                    if new_engine != "gguf" and "tr" in core.LLAMA.procs:
                        core.LLAMA.stop("tr")
                        JOB["msg"] = "Đã dừng model dịch Local AI và giải phóng VRAM."
                    if engine_changed or stale_tr_server:
                        ST["eng"].release_translator()
                    for k, v in d.items():
                        if isinstance(v, dict) and isinstance(ST["cfg"].get(k), dict):
                            ST["cfg"][k].update(v)
                        else:
                            ST["cfg"][k] = v
                    core.save_settings(ST["cfg"])
                    core.apply_typeset(ST["cfg"])
                    c = ST["cfg"]
                    if "gguf" in (c["tr"]["engine"], c["ocr"]["engine"]) and not core.LLAMA.exe(c) and not JOB["busy"]:
                        try:
                            start_download(c["gguf"].get("backend", "vulkan"))  # tai san, lan Chay dau khoi cho
                        except Exception:  # noqa
                            pass
                    return self.send(200, ST["cfg"])
                finally:
                    if lock_acquired:
                        ENGINE_SWITCH_LOCK.release()
            if method == "POST" and p == "/api/run":
                d = json.loads(self.body() or b"{}")
                start_job(d.get("ids") or list(ST["order"]), bool(d.get("only_missing")), bool(d.get("redetect")), bool(d.get("export")), d.get("stages"))
                return self.send(200, JOB)
            if method == "POST" and p == "/api/import_folder":
                d = json.loads(self.body() or b"{}")
                folder = d.get("path", "")
                if JOB["busy"]:
                    return self.send(409, {"error": "Đang chạy tác vụ, không thể mở workspace khác."})
                if not os.path.isdir(folder):
                    return self.send(400, "Không thấy thư mục: %s" % folder)
                if d.get("replace"):
                    ST["pages"].clear()
                    ST["order"].clear()
                root, pages, errs = os.path.basename(folder.rstrip("\\/")) or "manga", [], []
                for rel in core.list_images(folder, bool(d.get("recursive", True))):
                    try:
                        with open(os.path.join(folder, rel), "rb") as f:
                            pg = core.Page(os.path.basename(rel), f.read(), rel, root)
                        ST["pages"][pg.id] = pg
                        ST["order"].append(pg.id)
                        pages.append(pg.info())
                    except Exception as e:  # noqa
                        errs.append("%s: %s" % (rel, e))
                return self.send(200, {"pages": pages, "errors": errs, "root": root})
            if method == "POST" and p == "/api/sort":
                ST["order"].sort(key=lambda i: (core.natural_key(ST["pages"][i].root), core.natural_key(ST["pages"][i].rel)))
                return self.send(200, {"order": ST["order"]})
            if method == "GET" and p == "/api/gpu":
                i = core.gpu_info()
                i["device"] = ST["cfg"].get("device", "auto")
                return self.send(200, i)
            if method == "POST" and p == "/api/gpu/enable":
                enable_gpu_and_restart()
                return self.send(200, {"ok": True})
            if method == "POST" and p == "/api/inpaint/download":
                start_lama_download(json.loads(self.body() or b"{}").get("what", "seg"))
                return self.send(200, JOB)
            if method == "POST" and p == "/api/ocr/download":
                start_ocr_download(json.loads(self.body() or b"{}").get("preset", core.OCR_DEFAULT_PRESET))
                return self.send(200, JOB)
            if method == "POST" and p == "/api/cancel":
                JOB["cancel"] = True
                return self.send(200, JOB)
            if method == "POST" and p == "/api/rerender":
                d = json.loads(self.body() or b"{}")
                start_rerender(d.get("ids") or list(ST["order"]))
                return self.send(200, JOB)
            if method == "GET" and p == "/api/fonts":
                return self.send(200, {"fonts": core.list_fonts(q.get("target", ST["cfg"]["target"])), "current": ST["cfg"].get("font", "")})
            if method == "GET" and p == "/api/fontpreview":
                if not q.get("path", "").lower().endswith((".ttf", ".otf")):
                    return self.send(400, "bad font")
                return self.send(200, core.font_preview(q["path"], q.get("target", "vi")), "image/png", {"Cache-Control": "max-age=86400"})
            if method == "GET" and p == "/api/export_directory":
                selected_dir = _pick_export_directory()
                return self.send(200, {"path": selected_dir or ""})
            if method == "GET" and p == "/api/save_dialog":
                ext = str(q.get("ext", "")).lower()
                default_name = _safe_export_name(q.get("name", "MangaTrans"))
                if not default_name.lower().endswith("." + ext):
                    default_name += "." + ext
                selected_path = _save_dialog(default_name, ext, q.get("title", "Lưu file xuất"))
                return self.send(200, {"path": selected_path or ""})
            if method == "POST" and p == "/api/export/images":
                d = json.loads(self.body() or b"{}")
                return self.send(200, export_image_files(d.get("ids", []), d.get("format"),
                                                         d.get("folder", ""), d.get("path", ""),
                                                         d.get("project_name", "MangaTrans")))
            if method == "POST" and p == "/api/export/text":
                d = json.loads(self.body() or b"{}")
                return self.send(200, export_page_text(d.get("id"), d.get("mode"), d.get("format"),
                                                       d.get("path", ""), d.get("regions")))
            if method == "POST" and p == "/api/export/text/all":
                d = json.loads(self.body() or b"{}")
                try:
                    result = export_all_text(d.get("mode"), d.get("format"), d.get("path", ""))
                except ValueError as e:
                    return self.send(400, {"error": str(e)})
                return self.send(200, result)
            if method == "POST" and p == "/api/export":
                d = json.loads(self.body() or b"{}")
                return self.send(200, export_pages(d.get("ids") or list(ST["order"])))
            if method == "POST" and p == "/api/test":
                if JOB["busy"]:
                    return self.send(409, {"error": "Đang chạy tác vụ, chưa thể kiểm tra engine lúc này."})
                if not ENGINE_SWITCH_LOCK.acquire(blocking=False):
                    return self.send(409, {"error": "Đang có yêu cầu dịch khác. Đợi hoàn tất rồi thử lại."})
                try:
                    if JOB["busy"]:
                        return self.send(409, {"error": "Đang chạy tác vụ, chưa thể kiểm tra engine lúc này."})
                    return self.send(200, {"text": test_translator()})
                finally:
                    ENGINE_SWITCH_LOCK.release()
            if method == "GET" and p == "/api/pick":
                try:
                    return self.send(200, {"path": core.pick_file(q.get("kind", ""))})
                except Exception as e:  # noqa
                    return self.send(200, {"path": "", "error": "Không mở được hộp thoại chọn file (%s). Hãy dán đường dẫn vào ô." % e})
            if method == "GET" and p == "/api/llama/status":
                exe = core.LLAMA.exe(ST["cfg"])
                return self.send(200, {"exe": exe or "", "tr": core.LLAMA.gpu_report("tr") if "tr" in core.LLAMA.procs else "",
                                       "ocr": core.LLAMA.gpu_report("ocr") if "ocr" in core.LLAMA.procs else ""})
            if method == "POST" and p == "/api/llama/download":
                start_download(json.loads(self.body() or b"{}").get("backend", "vulkan"))
                return self.send(200, JOB)
            if method == "GET" and p == "/api/llm/models":
                return self.send(200, {"models": core.list_models(q["endpoint"], q.get("key", ""))})
            return self.send(404, {"error": "not found"})
        except Exception as e:  # noqa
            log_error(traceback.format_exc())
            return self.send(500, str(e))

    def do_GET(self):
        self.handle_any("GET")

    def do_POST(self):
        self.handle_any("POST")


def make_server():
    return ThreadingHTTPServer(("127.0.0.1", 0), H)


def main():
    srv = make_server()
    url = "http://127.0.0.1:%d/" % srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        import webview
        webview.create_window("MangaTrans", url, width=1440, height=880, min_size=(1000, 600))
        webview.start()
    except Exception as e:  # noqa
        print("Không mở được cửa sổ riêng (%s), dùng trình duyệt: %s" % (e, url))
        webbrowser.open(url)
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
