from __future__ import annotations

import re

from .common import rows_to_markdown


# 提取 Word 段落和表格，转换为统一的文档块结构。
def extract_docx(path: str) -> dict:
    # 仅处理 DOCX 时加载 python-docx，其他格式的工作进程无需初始化它。
    from docx import Document
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    d = Document(path)
    blocks = []
    for child in d.element.body.iterchildren():
        tag = child.tag.split("}")[-1]
        if tag == "p":
            para = Paragraph(child, d)
            text = para.text.strip()
            if not text:
                continue
            style = ""
            try:
                style = para.style.name or ""
            except Exception:
                pass
            low = style.lower()
            is_heading = low.startswith("heading") or style.startswith("标题")
            level = 1
            if is_heading:
                m = re.search(r"(\d+)\s*$", style)
                level = int(m.group(1)) if m else 1
            blocks.append({"type": "heading" if is_heading else "text", "text": text,
                           "bbox": None, "size": 0, "bold": False, "level": level if is_heading else 0})
        elif tag == "tbl":
            tbl = Table(child, d)
            rows = []
            for r in tbl.rows:
                rows.append([c.text.replace("\n", " ").strip() for c in r.cells])
            md = rows_to_markdown(rows)
            if md:
                blocks.append({"type": "table", "text": md, "bbox": None, "size": 0, "bold": False})
    try:
        meta_title = (d.core_properties.title or "").strip()
    except Exception:
        meta_title = ""
    return {"pages": [{"page": 0, "ocr": False, "blocks": blocks}], "warnings": [],
            "meta": {"meta_title": meta_title}}
