from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from collections import Counter, defaultdict
from math import ceil

from .config import load_config
from .state import (add_reject, clear_rejects, connect, data_paths, merge_metrics, now, set_asset)

PLACEHOLDER_RE = re.compile(r"【占位说明】|待公司提供内部资料|待人工补采|占位卡")
NUM_ONLY_RE = re.compile(r"^\d{1,4}$")
_ZERO_WIDTH = re.compile(r"[\u200b-\u200d\u2060\ufeff]")
_FW = str.maketrans({chr(c): chr(c - 0xFEE0) for c in list(range(0xFF10, 0xFF1A)) + list(range(0xFF21, 0xFF3B)) + list(range(0xFF41, 0xFF5B))})


# 为识别重复内容生成可比较的文本键，不直接替换展示原文。
def norm_key(line: str) -> str:
    return re.sub(r"\s+", "", re.sub(r"\d+", "#", line))


def normalize_text(t: str) -> str:
    t = t.replace("\u00a0", " ").replace("\u3000", " ")
    t = _ZERO_WIDTH.sub("", t)
    t = t.translate(_FW)
    t = re.sub(r"[ \t]{2,}", " ", t)
    t = re.sub(r"([A-Za-z])-\n(?=[a-z])", r"\1", t)
    t = re.sub(r"\n{3,}", "\n\n", t)
    return t.strip()


def garbled_ratio(text: str) -> float:
    total = bad = 0
    for ch in text:
        if ch in "\n\r\t":
            continue
        total += 1
        if ch == "\ufffd":
            bad += 1
            continue
        if unicodedata.category(ch) in ("Co", "Cn", "Cs", "Cc"):
            bad += 1
    return bad / max(1, total)


def _eff_len(s: str) -> int:
    return sum(2 if ord(ch) > 127 else 1 for ch in s)


def _clean_blocks(doc: dict, cfg: dict) -> tuple[list[dict], Counter, list[str]]:
    ccfg = cfg["clean"]
    pages = doc.get("pages") or []
    n_pages = max(1, len(pages))

    pages_with_key: dict[str, set] = defaultdict(set)
    key_occ: Counter = Counter()
    key_line: dict[str, str] = {}
    for pi, pg in enumerate(pages):
        for b in pg.get("blocks", []):
            if b.get("type") == "table":
                continue
            for ln in b.get("text", "").split("\n"):
                s = ln.strip()
                if not s:
                    continue
                k = norm_key(s)
                pages_with_key[k].add(pi)
                key_occ[k] += 1
                key_line.setdefault(k, s)

    boiler: set[str] = set()
    if n_pages >= 3:
        page_thr = max(int(ccfg["boilerplate_min_pages"]), ceil(ccfg["boilerplate_page_ratio"] * n_pages))
        for k, pgs in pages_with_key.items():
            # 页频规则只删足够长的行（短标签如 Values / Bitmask 是正文/表头，不能按页频删）
            if len(pgs) >= page_thr and _eff_len(key_line.get(k, k)) >= 10:
                boiler.add(k)
    repeat_n = int(ccfg["boilerplate_repeat_count"])
    # 重复规则同样要求覆盖到足够比例的页：既删掉长页眉/长提示（如 ArduPilot 的 Note 行），
    # 又保留只在部分页里重复的正常内容（如多语言规格里的同一数值）。
    repeat_thr = max(repeat_n, ceil(0.3 * n_pages))
    for k, n in key_occ.items():
        if n >= repeat_thr and _eff_len(key_line.get(k, k)) >= 18:
            boiler.add(k)

    # 页码识别：只看「整块仅一个数字」的块，且数字与该页序号保持固定偏移（跨页序列推断），
    # 这样 ArduPilot 参数表里成百上千个数字行/数值单元格不会被当成页码删掉。
    cands: list[tuple[int, int, int]] = []
    for pi, pg in enumerate(pages):
        for bi, b in enumerate(pg.get("blocks", [])):
            if b.get("type") != "text":
                continue
            t = (b.get("text") or "").strip()
            if NUM_ONLY_RE.match(t):
                cands.append((pi, bi, int(t)))
    page_num_keys: set[tuple[int, int]] = set()
    if n_pages >= 3 and cands:
        offsets = Counter(v - pi for pi, _, v in cands)
        d, cnt = offsets.most_common(1)[0]
        if cnt >= max(3, int(0.25 * n_pages)):
            page_num_keys = {(pi, bi) for pi, bi, v in cands if v - pi == d}

    removed: Counter = Counter()
    out_pages = []
    for pi, pg in enumerate(pages):
        nb = []
        for bi, b in enumerate(pg.get("blocks", [])):
            text = b.get("text", "")
            if b.get("type") == "table":
                nb.append(dict(b))
                continue
            if (pi, bi) in page_num_keys:
                removed["<page_num>"] += 1
                continue
            kept = []
            for ln in text.split("\n"):
                s = ln.strip()
                if s and norm_key(s) in boiler:
                    removed[s] += 1
                    continue
                kept.append(ln.rstrip())
            text = normalize_text("\n".join(kept))
            if text.strip():
                b2 = dict(b)
                b2["text"] = text
                nb.append(b2)
        out_pages.append({"page": pg.get("page"), "ocr": pg.get("ocr", False), "blocks": nb})
    top_removed = [f"{k} x{n}" for k, n in removed.most_common(30)]
    return out_pages, removed, top_removed


# 按页清洗正文并记录清理指标，保留后续切块和引用需要的结构。
def clean_doc(doc: dict, cfg: dict) -> dict:
    ccfg = cfg["clean"]
    kind = doc["kind"]
    pages = doc.get("pages") or []

    if kind == "csv":
        rows = doc.get("rows") or []
        text_all = "\n".join(" ".join(c for c in r if c) for r in rows)
        total_chars = len(re.sub(r"\s", "", text_all))
        cleaned = {
            "doc_id": doc["doc_id"], "rel_path": doc["rel_path"], "kind": kind,
            "title": doc["title"], "category": doc["category"],
            "pages": [], "rows": rows, "warnings": doc.get("warnings", []),
            "meta": doc.get("meta", {}),
            "clean": {"chars": total_chars, "removed_lines": 0, "removed_top": [],
                      "garbled_ratio": garbled_ratio(text_all), "n_pages": 0, "empty_pages": 0},
        }
        return cleaned

    if kind in ('xls','xlsx','ppt','pptx','md'):
        out_pages,removed,top_removed=pages,Counter(),[]
    else:
        out_pages, removed, top_removed = _clean_blocks(doc, cfg)

    text_parts = []
    empty_pages = 0
    for pg in out_pages:
        pg_text = "\n".join(b.get("text", "") for b in pg["blocks"] if b.get("type") == "text")
        if len(re.sub(r"\s", "", pg_text)) < 25:
            empty_pages += 1
        text_parts += [b.get("text", "") for b in pg["blocks"]]
    total_chars = len(re.sub(r"\s", "", "\n".join(text_parts)))
    gr = garbled_ratio("\n".join(text_parts))

    cleaned = {
        "doc_id": doc["doc_id"], "rel_path": doc["rel_path"], "kind": kind,
        "title": doc["title"], "category": doc["category"],
        "pages": out_pages, "warnings": doc.get("warnings", []),
        "meta": doc.get("meta", {}),
        "clean": {"chars": total_chars, "removed_lines": sum(removed.values()),
                  "removed_top": top_removed, "garbled_ratio": round(gr, 4),
                  "n_pages": len(out_pages), "empty_pages": empty_pages},
    }
    return cleaned


def quality_gate(doc: dict, cfg: dict) -> tuple[str | None, str]:
    """返回 (reason, detail)；reason=None 表示通过。"""
    ccfg = cfg["clean"]
    c = doc["clean"]
    if c["garbled_ratio"] > float(ccfg["garbled_ratio"]):
        return "garbled", f"garbled_ratio={c['garbled_ratio']}"
    if doc["kind"] in ("xls","xlsx","ppt","pptx","md"):
        return (None,"") if c["chars"] else ("empty","没有正文")
    if c["n_pages"] >= 4 and c["empty_pages"] / c["n_pages"] > 0.8 and c["chars"] < 400:
        return "scanned_no_text", f"empty_pages={c['empty_pages']}/{c['n_pages']}"
    if c["chars"] < int(ccfg["min_doc_chars"]):
        return "too_short", f"chars={c['chars']}"
    return None, ""


# 清洗成功后才推进台账状态。未通过质量检查的文档记录拒收原因。
def run_clean(cfg: dict | None = None, only: str | None = None, include_all: bool = False) -> dict:
    cfg = cfg or load_config()
    conn = connect(cfg)
    paths = data_paths(cfg)
    cond = ("extracted", "cleaned", "chunked") if include_all else ("extracted",)
    rows = conn.execute(
        "SELECT * FROM assets WHERE status IN (%s) ORDER BY rel_path" % ",".join("?" * len(cond)), cond
    ).fetchall()
    if only:
        rows = [r for r in rows if only in r["rel_path"] or only == r["doc_id"]]

    seen_text: dict[str, str] = {}
    cleaned_n, rejected = 0, []
    for r in rows:
        doc_id, rel = r["doc_id"], r["rel_path"]
        raw = json.loads((paths["extracted"] / f"{doc_id}.json").read_text(encoding="utf-8"))
        doc = clean_doc(raw, cfg)
        nc = doc["clean"]
        clear_rejects(conn, doc_id, "clean")

        # 文档级重复（去空白后文本 hash）
        body = "\n".join(b.get("text", "") for pg in doc.get("pages", []) for b in pg.get("blocks", []))
        if doc["kind"] == "csv":
            body = "\n".join(" ".join(row) for row in doc.get("rows", []))
        th = hashlib.sha1(re.sub(r"\s", "", body).encode("utf-8")).hexdigest() if nc["chars"] else ""
        if th and th in seen_text:
            reason, detail = "duplicate", f"duplicate_of:{seen_text[th]}"
        elif PLACEHOLDER_RE.search(body[:300]):
            reason, detail = "placeholder", "占位说明文件（待补资料）"
        else:
            if th:
                seen_text[th] = doc_id
            reason, detail = quality_gate(doc, cfg)

        if reason:
            add_reject(conn, doc_id, "clean", reason, detail)
            set_asset(conn, doc_id, status="rejected", error=reason)
            merge_metrics(conn, doc_id, chars=nc["chars"], garbled_ratio=nc["garbled_ratio"],
                          removed_lines=nc["removed_lines"])
            conn.commit()
            rejected.append({"doc_id": doc_id, "rel_path": rel, "reason": reason, "detail": detail})
            print(f"[rej] {rel} | {reason} | {detail}", flush=True)
            continue

        doc["cleaned_at"] = now()
        (paths["cleaned"] / f"{doc_id}.json").write_text(
            json.dumps(doc, ensure_ascii=False), encoding="utf-8")
        set_asset(conn, doc_id, status="cleaned", error=None)
        merge_metrics(conn, doc_id, chars=nc["chars"], garbled_ratio=nc["garbled_ratio"],
                      removed_lines=nc["removed_lines"])
        conn.commit()
        cleaned_n += 1
        print(f"[ok]  {rel} | chars={nc['chars']} removed={nc['removed_lines']} "
              f"garble={nc['garbled_ratio']} empty_pages={nc['empty_pages']}/{nc['n_pages']}", flush=True)

    report = {"generated_at": now(), "processed": len(rows), "cleaned": cleaned_n, "rejected": rejected}
    (paths["reports"] / "clean.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"clean: cleaned={cleaned_n} rejected={len(rejected)}")
    return report
