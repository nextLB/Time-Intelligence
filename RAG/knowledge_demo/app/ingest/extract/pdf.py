from __future__ import annotations

import re

from ..config import load_config


def rows_to_markdown(rows: list[list[str]]) -> str:
    if not rows:
        return ""
    rows = [[(c or "").replace("\n", " ").replace("|", "\\|").strip() for c in r] for r in rows]
    width = max(len(r) for r in rows)
    rows = [r + [""] * (width - len(r)) for r in rows]
    header, body = rows[0], rows[1:]

    def line(r):
        return "| " + " | ".join(r) + " |"

    out = [line(header), "| " + " | ".join(["---"] * width) + " |"]
    out += [line(r) for r in body]
    return "\n".join(out)


def _overlap_ratio(a, b) -> float:
    ax0, ay0, ax1, ay1 = a
    bx0, by0, bx1, by1 = b
    ix0, iy0 = max(ax0, bx0), max(ay0, by0)
    ix1, iy1 = min(ax1, bx1), min(ay1, by1)
    if ix1 <= ix0 or iy1 <= iy0:
        return 0.0
    inter = (ix1 - ix0) * (iy1 - iy0)
    area = max(1e-6, (ax1 - ax0) * (ay1 - ay0))
    return inter / area


_ocr_engine = None


# 按需初始化文字识别引擎，普通文本页无需承担初始化成本。
def _get_ocr():
    global _ocr_engine
    if _ocr_engine is None:
        import os
        from rapidocr import RapidOCR
        threads = int(os.environ.get("DS3_OCR_THREADS", "2"))
        # 多进程并行抽取时限制每个 OCR 会话的线程，避免线程池互相抢占
        _ocr_engine = RapidOCR(params={
            "EngineConfig.onnxruntime.intra_op_num_threads": threads,
            "EngineConfig.onnxruntime.inter_op_num_threads": 1,
            "EngineConfig.onnxruntime.enable_hyper_threading": False,
        })
    return _ocr_engine


def _ocr_page(page, dpi: int, max_side: int = 1600) -> str:
    import numpy as np
    try:
        import pymupdf as fitz
    except ImportError:
        import fitz
    r = page.rect
    zoom = min(dpi / 72.0, max_side / max(1.0, r.width, r.height))
    pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom))
    arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.h, pix.w, pix.n)
    if pix.n == 4:
        arr = arr[:, :, :3]
    bgr = np.ascontiguousarray(arr[:, :, ::-1])
    out = _get_ocr()(bgr)
    txts = getattr(out, "txts", None) or ()
    scores = getattr(out, "scores", None) or ()
    if not txts:
        return ""
    kept = [t for i, t in enumerate(txts) if i >= len(scores) or scores[i] >= 0.3]
    return "\n".join(t.strip() for t in kept if t and t.strip())


def _stream_bytes(doc, page) -> int:
    try:
        total = 0
        for x in page.get_contents():
            s = doc.xref_stream(x)
            if s:
                total += len(s)
        return total
    except Exception:
        return 0


# 按页提取文本和表格，文字不足时尝试识别页面图像。
def extract_pdf(path: str, cfg: dict) -> dict:
    try:
        import pymupdf as fitz
    except ImportError:  # 兼容旧版 PyMuPDF 的导入名称
        import fitz

    ecfg = cfg["extract"]
    ocr_min = int(ecfg["ocr_min_chars"])
    dpi = int(ecfg["ocr_dpi"])
    max_side = int(ecfg.get("ocr_max_side", 1600))
    stream_max = int(ecfg.get("table_stream_max_kb", 800)) * 1024

    doc = fitz.open(path)
    pages: list[dict] = []
    warnings: list[str] = []
    ocr_pages = 0
    table_count = 0

    for i, page in enumerate(doc):
        blocks: list[dict] = []
        tab_rects: list[list[float]] = []
        raw_chars = 0
        try:
            tables = []
            if _stream_bytes(doc, page) <= stream_max:
                try:
                    found = page.find_tables()
                    tables = list(getattr(found, "tables", found) or [])
                except Exception as exc:  # 表格检测出错时仍保留页面正文
                    tables = []
                    if len(warnings) < 20:
                        warnings.append(f"page {i + 1} find_tables: {type(exc).__name__}")
            for t in tables:
                try:
                    md = t.to_markdown()
                except Exception:
                    md = ""
                if md and md.strip():
                    bbox = [float(x) for x in t.bbox]
                    blocks.append({"type": "table", "text": md.strip(), "bbox": bbox,
                                   "size": 0, "bold": False})
                    tab_rects.append(bbox)
                    table_count += 1

            d = page.get_text("dict")
            for b in d.get("blocks", []):
                if b.get("type") != 0:
                    continue
                lines, sizes, bold = [], [], False
                for ln in b.get("lines", []):
                    txt = "".join(s.get("text", "") for s in ln.get("spans", []))
                    raw_chars += len(txt.strip())
                    if txt.strip():
                        lines.append(txt)
                    for s in ln.get("spans", []):
                        t = s.get("text", "") or ""
                        if t and s.get("size"):
                            sizes.append((float(s["size"]), len(t)))
                        if (s.get("flags", 0) & 16) or "bold" in str(s.get("font", "")).lower():
                            bold = True
                text = "\n".join(lines).strip()
                if not text:
                    continue
                bbox = [float(x) for x in b.get("bbox", (0, 0, 0, 0))]
                if any(_overlap_ratio(bbox, tr) > 0.5 for tr in tab_rects):
                    continue
                wsize = sum(s * n for s, n in sizes) / sum(n for _, n in sizes) if sizes else 0.0
                blocks.append({"type": "text", "text": text, "bbox": bbox,
                               "size": round(wsize, 2), "bold": bool(bold)})
        except Exception as exc:
            warnings.append(f"page {i + 1} extract: {type(exc).__name__}: {exc}")

        ocr_flag = False
        if raw_chars < ocr_min:
            try:
                ocr_text = _ocr_page(page, dpi, max_side)
            except Exception as exc:
                ocr_text = ""
                warnings.append(f"page {i + 1} ocr: {type(exc).__name__}: {exc}")
            if len(ocr_text.strip()) >= ocr_min:
                blocks.append({"type": "text", "text": ocr_text.strip(),
                               "bbox": [0.0, 0.0, float(page.rect.width), float(page.rect.height)],
                               "size": 0, "bold": False})
                ocr_flag = True
                ocr_pages += 1
            elif ocr_text.strip():
                # 有少量字也保留，但不影响空页判定
                blocks.append({"type": "text", "text": ocr_text.strip(),
                               "bbox": [0.0, 0.0, float(page.rect.width), float(page.rect.height)],
                               "size": 0, "bold": False})
                ocr_flag = True
                ocr_pages += 1

        pages.append({"page": i, "ocr": ocr_flag, "blocks": blocks})

    meta = doc.metadata or {}
    result = {
        "pages": pages,
        "warnings": warnings,
        "meta": {
            "pdf_pages": doc.page_count,
            "meta_title": (meta.get("title") or "").strip(),
            "ocr_pages": ocr_pages,
            "tables": table_count,
        },
    }
    doc.close()
    return result
