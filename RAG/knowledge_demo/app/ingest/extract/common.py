from __future__ import annotations


# 把单元格整理为等宽列数的 Markdown 表格，便于切块时保留表头。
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


def overlap_ratio(a, b) -> float:
    ax0, ay0, ax1, ay1 = a
    bx0, by0, bx1, by1 = b
    ix0, iy0 = max(ax0, bx0), max(ay0, by0)
    ix1, iy1 = min(ax1, bx1), min(ay1, by1)
    if ix1 <= ix0 or iy1 <= iy0:
        return 0.0
    inter = (ix1 - ix0) * (iy1 - iy0)
    area = max(1e-6, (ax1 - ax0) * (ay1 - ay0))
    return inter / area
