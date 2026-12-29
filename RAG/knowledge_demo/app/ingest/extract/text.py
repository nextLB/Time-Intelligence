from __future__ import annotations

import csv
import io
import re


# 尝试多种编码读取文本，兼容不同来源的中文资料。
def read_text_auto(path: str) -> str:
    with open(path, "rb") as f:
        raw = f.read()
    for enc in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


_HEAD = re.compile(r"^(#{1,6})\s+(.*)$")


def extract_txt(path: str) -> dict:
    text = read_text_auto(path).replace("\r\n", "\n").replace("\r", "\n")
    blocks = []
    buf: list[str] = []

    def flush():
        if buf:
            blocks.append({"type": "text", "text": "\n".join(buf).strip(), "bbox": None,
                           "size": 0, "bold": False})
            buf.clear()

    for line in text.split("\n"):
        m = _HEAD.match(line.strip())
        if m:
            flush()
            blocks.append({"type": "heading", "text": m.group(2).strip(), "bbox": None,
                           "size": 0, "bold": False, "level": len(m.group(1))})
        elif not line.strip():
            flush()
        else:
            buf.append(line.rstrip())
    flush()
    return {"pages": [{"page": 0, "ocr": False, "blocks": blocks}], "warnings": [],
            "meta": {"meta_title": ""}}


# 按行读取清单并保留字段名，供后续分组切块使用。
def extract_csv(path: str) -> dict:
    text = read_text_auto(path)
    rows = list(csv.reader(io.StringIO(text)))
    rows = [[c.strip() for c in r] for r in rows if any(c.strip() for c in r)]
    if not rows:
        return {"pages": [], "rows": [], "warnings": [], "meta": {"meta_title": ""}}
    return {"pages": [], "rows": rows, "warnings": [], "meta": {"meta_title": ""}}
