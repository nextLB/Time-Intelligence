from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from pathlib import Path

from .config import load_config
from .state import add_reject, clear_rejects, connect, data_paths, merge_metrics, now, set_asset

MD_HEAD = re.compile(r"^(#{1,6})\s+(\S.*)$")
NUM_HEAD = re.compile(r"^\d+(?:\.\d+){0,3}[\s、.．]\s*\S")
CN_HEAD = re.compile(r"^第?[一二三四五六七八九十]+[、.．]\s*\S")
CHAP_HEAD = re.compile(r"^第\s*[一二三四五六七八九十百\d]+\s*[章节条部分篇]")


def _sha1(s: str) -> str:
    return hashlib.sha1(s.encode("utf-8")).hexdigest()


# ----------------------------------------------------------------------------
# 文本切分
# ----------------------------------------------------------------------------

def split_to_pieces(text: str, size: int) -> list[str]:
    if len(text) <= size:
        return [text]
    for sep in ("\n\n", "\n", "。", "！", "？", "；", " "):
        if sep in text:
            parts = text.split(sep)
            parts = [p + sep for p in parts[:-1]] + [parts[-1]]
            parts = [p for p in parts if p]
            if len(parts) <= 1:
                continue
            out, buf = [], ""
            for p in parts:
                if len(p) > size:
                    if buf:
                        out.append(buf)
                        buf = ""
                    out.extend(split_to_pieces(p, size))
                elif len(buf) + len(p) > size:
                    out.append(buf)
                    buf = p
                else:
                    buf += p
            if buf:
                out.append(buf)
            return [x for x in out if x]
    return [text[i:i + size] for i in range(0, len(text), size)]


def _tail(cur: str, overlap: int) -> str:
    if overlap <= 0:
        return ""
    tail = cur[-overlap:]
    for i, ch in enumerate(tail):
        if ch in "。！？；\n":
            return tail[i + 1:]
    return tail


# 合并相邻文本片段，分块边界保留部分重叠内容以减少上下文丢失。
def chunk_text(text: str, size: int, overlap: int) -> list[str]:
    text = text.strip()
    if not text:
        return []
    if len(text) <= size:
        return [text]
    pieces = split_to_pieces(text, size)
    chunks, cur = [], ""
    for p in pieces:
        if cur and len(cur) + len(p) > size:
            chunks.append(cur.strip())
            cur = _tail(cur, overlap) + p
        else:
            cur += p
    if cur.strip():
        chunks.append(cur.strip())
    return [c for c in chunks if c.strip()]


# 长表拆分时为后续分块保留表头，使单个命中也能解释列含义。
def split_table(md: str, table_max: int) -> list[str]:
    if len(md) <= table_max:
        return [md]
    lines = md.split("\n")
    if any(len(x) > table_max for x in lines):
        # 有单元格合成长段（<br> 拼接）时整行超限，退回按文本切
        return chunk_text(md, table_max, 0)
    is_md_table = len(lines) >= 2 and lines[0].lstrip().startswith("|")
    sep_re = re.compile(r"^\s*\|?[\s:|-]+\|?\s*$")
    if is_md_table and sep_re.match(lines[1]):
        header, rows = lines[:2], lines[2:]
    else:
        return chunk_text(md, table_max, 0)
    out, cur = [], []
    base = sum(len(x) + 1 for x in header)
    cur_len = base
    for r in rows:
        if cur and cur_len + len(r) + 1 > table_max:
            out.append("\n".join(header + cur))
            cur, cur_len = [], base
        cur.append(r)
        cur_len += len(r) + 1
    if cur:
        out.append("\n".join(header + cur))
    return out or [md]


# ----------------------------------------------------------------------------
# 标题识别
# ----------------------------------------------------------------------------

def body_font_size(pages: list[dict]) -> float:
    cnt: Counter = Counter()
    for pg in pages:
        for b in pg.get("blocks", []):
            if b.get("type") == "text" and b.get("size"):
                cnt[round(float(b["size"]) * 2) / 2] += len(b.get("text", ""))
    if not cnt:
        return 0.0
    return float(cnt.most_common(1)[0][0])


_SENT_PUNCT = set("，、；：。！？,;:!?")


def _strip_numbering(t: str) -> str:
    m = re.match(r"^(?:\d+(?:\.\d+)*[.．、]?\s*|[一二三四五六七八九十]+、|第[一二三四五六七八九十百\d]+[章节条部分篇]\s*)", t)
    return t[m.end():].strip() if m else t


def _numbered_ok(t: str) -> bool:
    """编号标题判定的收紧：后面不能像句子（带逗号/分号/冒号/句点等），避免把列表条目当标题。"""
    rest = _strip_numbering(t)
    if not rest:
        return False
    return not any(ch in _SENT_PUNCT or ch == "." for ch in rest)


# 结合版式和编号筛选标题，减少普通列表被误识别为章节的情况。
def head_candidate(b: dict, body_size: float) -> bool:
    if b.get("type") == "heading":
        return True
    if b.get("type") != "text":
        return False
    t = (b.get("text") or "").strip()
    if not t or "\n" in t or len(t) > 80:
        return False
    if t[-1] in "。．.；;，,、：:":
        return False
    if re.search(r"https?://|www\.", t):
        return False
    if MD_HEAD.match(t) or CHAP_HEAD.match(t):
        return True
    if (NUM_HEAD.match(t) or CN_HEAD.match(t)) and len(t) <= 50 and _numbered_ok(t):
        return True
    size = float(b.get("size") or 0)
    if body_size > 0 and size >= body_size * 1.12:
        return len(t) <= 60
    if b.get("bold") and size >= body_size * 0.95 and len(t) <= 60:
        return True
    return False


def head_level(b: dict, body_size: float) -> int:
    t = (b.get("text") or "").strip()
    m = MD_HEAD.match(t)
    if m:
        return len(m.group(1))
    if b.get("type") == "heading" and b.get("level"):
        return int(b["level"])
    m = re.match(r"^(\d+(?:\.\d+)*)", t)
    if m and NUM_HEAD.match(t):
        return m.group(1).count(".") + 1
    if CHAP_HEAD.match(t):
        return 2 if re.search(r"[节条]", t) else 1
    if CN_HEAD.match(t):
        return 1
    size = float(b.get("size") or 0)
    if body_size > 0 and size > 0:
        r = size / body_size
        return 1 if r >= 1.5 else (2 if r >= 1.25 else 3)
    return 3


# ----------------------------------------------------------------------------
# 构建 chunk
# ----------------------------------------------------------------------------

def _cap_parts(parts: list[dict], cap: int) -> list[dict]:
    out: list[dict] = []
    for p in parts:
        if p.get('structured') or len(p["body"]) <= cap:
            out.append(p)
            continue
        for c in chunk_text(p["body"], cap, 0):
            q = dict(p)
            q["body"] = c
            out.append(q)
    return out


def _postprocess(parts: list[dict], tmin: int, maxlen: int, cap: int | None = None) -> tuple[list[dict], dict]:
    stats = {"dup": 0, "short": 0}
    if cap:
        parts = _cap_parts(parts, cap)
    seen = set()
    uniq = []
    for p in parts:
        key = re.sub(r"\s+", "", p["body"])
        if not key:
            continue
        if p.get('structured'):
            key=(p['page'],key)
        if key in seen:
            stats["dup"] += 1
            continue
        seen.add(key)
        uniq.append(p)

    res: list[dict] = []
    pending = ""
    for p in uniq:
        body = (pending + "\n" + p["body"]).strip() if pending else p["body"]
        pending = ""
        if len(body) < tmin:
            if res and res[-1].get('structured'):
                if body != str(p['page']+1):
                    res.append(p)
                continue
            if res:
                res[-1]["body"] = (res[-1]["body"] + "\n" + body).strip()
            else:
                pending = body
            continue
        p["body"] = body
        res.append(p)
    if pending:
        stats["short"] += 1
    return res, stats


# 同时生成用于检索的短分块和用于回查的完整章节，保留原文位置。
def build_parts(doc: dict, cfg: dict):
    ccfg = cfg["chunk"]
    size, overlap = int(ccfg["size"]), int(ccfg["overlap"])
    table_max = int(ccfg["table_max"])
    kind = doc["kind"]

    if kind in ("xls","xlsx","ppt","pptx","md"):
        from .extract.formats import parts as format_parts
        return format_parts(doc)
    if kind == "csv":
        rows = doc.get("rows") or []
        parts: list[dict] = []
        if not rows:
            return parts, [], {"dup": 0, "short": 0}
        header, data = rows[0], rows[1:]
        lines = []
        for r in data:
            seg = []
            for j, v in enumerate(r):
                v = (v or "").strip()
                if not v:
                    continue
                key = header[j] if j < len(header) else f"列{j + 1}"
                seg.append(f"{key}: {v}")
            if seg:
                lines.append("；".join(seg))
        per = int(ccfg["csv_rows_per_chunk"])
        cur: list[str] = []
        for ln in lines:
            if cur and (len(cur) >= per or sum(len(x) + 1 for x in cur) + len(ln) > 800):
                parts.append({"section": "", "body": "\n".join(cur), "page": 0, "kind": "table"})
                cur = []
            cur.append(ln)
        if cur:
            parts.append({"section": "", "body": "\n".join(cur), "page": 0, "kind": "table"})
        sections = [{"doc_id": doc["doc_id"], "section": "", "text": "\n".join(lines),
                     "first_page": 0, "last_page": 0, "chars": sum(len(x) for x in lines)}] if lines else []
        parts, stats = _postprocess(parts, int(ccfg["min"]), int(ccfg["max"]), table_max)
        return parts, sections, stats

    pages = doc.get("pages") or []
    from .continuation import repair
    repair(pages)
    body_size = body_font_size(pages)
    flat: list[tuple[int, dict]] = []
    for pg in pages:
        for b in pg.get("blocks", []):
            flat.append((int(pg.get("page", 0) or 0), b))

    flags = [head_candidate(b, body_size) for _, b in flat]
    counts = Counter((flat[i][1].get("text") or "").strip() for i, h in enumerate(flags) if h)
    flags = [h and counts[(b.get("text") or "").strip()] <= 3 for h, (_, b) in zip(flags, flat)]
    doc_has_cn = any(
        CN_HEAD.match((b.get("text") or "").strip()) or CHAP_HEAD.match((b.get("text") or "").strip())
        for _, b in flat
    )

    parts: list[dict] = []
    sections: dict[str, dict] = {}
    stack: list[tuple[int, str]] = []
    buf: list[str] = []
    buf_pages: list[int] = []

    def cur_section() -> str:
        return " > ".join(t for _, t in stack)

    def sec_add(sec: str, text: str, page: int):
        s = sections.get(sec)
        if s is None:
            sections[sec] = {"section": sec, "texts": [text], "first_page": page, "last_page": page}
        else:
            s["texts"].append(text)
            s["first_page"] = min(s["first_page"], page)
            s["last_page"] = max(s["last_page"], page)

    def flush():
        nonlocal buf, buf_pages
        if not buf:
            return
        text = "\n".join(buf).strip()
        first = buf_pages[0] if buf_pages else 0
        last = buf_pages[-1] if buf_pages else first
        buf, buf_pages = [], []
        if not text:
            return
        sec = cur_section()
        for c in chunk_text(text, size, overlap):
            parts.append({"section": sec, "body": c, "page": first, "kind": "text"})
        sec_add(sec, text, first)
        if last != first:
            # 记录尾页
            sections[sec]["last_page"] = max(sections[sec]["last_page"], last)

    for (pno, b), is_head in zip(flat, flags):
        text = (b.get("text") or "").strip()
        if not text:
            continue
        if b.get("type") == "table":
            flush()
            sec = cur_section()
            if 'rows_v5' in b:
                for row in b['rows_v5']:
                    parts.append(dict(section=sec,body=b['header_v5']+row,page=pno,kind='table',structured=True))
                sec_add(sec,text,pno)
                continue
            for tb in split_table(text, table_max):
                parts.append({"section": sec, "body": tb, "page": pno, "kind": "table"})
            sec_add(sec, text, pno)
            continue
        if is_head:
            flush()
            level = head_level(b, body_size)
            if doc_has_cn and NUM_HEAD.match(text) and not re.match(r"^\d+\.\d", text):
                level = max(level, 2)
            htext = re.sub(r"^#{1,6}\s+", "", text).strip()
            while stack and stack[-1][0] >= level:
                stack.pop()
            stack.append((level, htext))
            continue
        buf.append(text)
        buf_pages.append(pno)
    flush()

    parts, stats = _postprocess(parts, int(ccfg["min"]), int(ccfg["max"]), table_max)

    section_rows = [
        {"doc_id": doc["doc_id"], "section": sec, "text": "\n\n".join(s["texts"]),
         "first_page": s["first_page"], "last_page": s["last_page"],
         "chars": len(re.sub(r"\s", "", "\n\n".join(s["texts"])))}
        for sec, s in sections.items()
    ]
    return parts, section_rows, stats


def _context_header(title: str, section: str) -> str:
    """为分块生成首行上下文。章节路径已含文档标题时去掉重复部分。"""
    sec = (section or "").strip()
    if sec:
        if sec == title:
            sec = ""
        elif sec.startswith(title + " > "):
            sec = sec[len(title) + 3:]
    return f"《{title}》" + (f" · {sec}" if sec else "")


# 增量模式只继承状态为已切块的文档，重新生成变更文档的分块和章节。
def run_chunk(cfg: dict | None = None, only: str | None = None, incremental=False) -> dict:
    cfg = cfg or load_config()
    conn = connect(cfg)
    paths = data_paths(cfg)
    root = cfg["paths"]["source_root"]
    from tokenizers import Tokenizer
    from .budget import expand
    tok = Tokenizer.from_file(str(cfg['paths']['model_dir'] / 'tokenizer.json'))
    tok.no_truncation()
    rows = conn.execute(
        "SELECT * FROM assets WHERE status IN ('cleaned','chunked') ORDER BY rel_path"
    ).fetchall()
    if only:
        raise ValueError("Partial chunk rebuild would replace the complete manifest")

    all_chunks: list[dict] = []
    all_sections: list[dict] = []
    stats_all = Counter()
    doc_n = 0
    keep = set()
    if incremental:
        keep = {r['doc_id'] for r in rows if r['status']=='chunked'}
        def carried(path):
            with path.open(encoding='utf8') as f:
                return [x for x in map(json.loads,f) if x['doc_id'] in keep]
        all_chunks=carried(paths['chunks'])
        all_sections=carried(paths['sections'])
        if {c['doc_id'] for c in all_chunks}!=keep:
            raise ValueError('已发布清单不完整，停止增量入库')
        doc_n=len(keep)
    for r in rows:
        if r['doc_id'] in keep:
            continue
        doc_id, rel = r["doc_id"], r["rel_path"]
        doc = json.loads((paths["cleaned"] / f"{doc_id}.json").read_text(encoding="utf-8"))
        parts, section_rows, st = build_parts(doc, cfg)
        stats_all["dup"] += st["dup"]
        stats_all["short"] += st["short"]
        if not parts:
            clear_rejects(conn, doc_id, "chunk")
            add_reject(conn, doc_id, "chunk", "no_chunks", "清洗后没有可切分的正文")
            set_asset(conn, doc_id, status="rejected", error="no_chunks")
            conn.commit()
            print(f"[rej] {rel} | no_chunks", flush=True)
            continue

        title, category = doc["title"], doc["category"]
        parts = list(expand(parts,title,_context_header,tok,cfg['embed']['max_length']))
        for i, p in enumerate(parts):
            body = p["body"].strip()
            h = _sha1(body)[:8]
            header = _context_header(title, p["section"])
            all_chunks.append({
                "chunk_id": f"{doc_id}_{i:04d}_{h}",
                "doc_id": doc_id,
                "title": title,
                "category": category,
                "kind": doc["kind"],
                "chunk_idx": i,
                "section": p["section"],
                "page": int(p["page"]),
                "page_label": str(int(p["page"]) + 1),
                "source": rel,
                "document": header + "\n" + body,
                "body_chars": len(body),
                "has_table": p["kind"] == "table",
                **({"location":p["place"]} if p.get("place") else {}),
            })
        for s in section_rows:
            s.update({"title": title, "category": category})
            all_sections.append(s)
        set_asset(conn, doc_id, status="chunked", error=None)
        merge_metrics(conn, doc_id, chunk_count=len(parts))
        conn.commit()
        doc_n += 1
        print(f"[ok]  {rel} | chunks={len(parts)} sections={len(section_rows)} "
              f"dup={st['dup']} short={st['short']}", flush=True)

    with open(paths["chunks"], "w", encoding="utf-8") as f:
        for c in all_chunks:
            f.write(json.dumps(c, ensure_ascii=False) + "\n")
    with open(paths["sections"], "w", encoding="utf-8") as f:
        for s in all_sections:
            f.write(json.dumps(s, ensure_ascii=False) + "\n")

    lens = [c["body_chars"] for c in all_chunks] or [0]
    report = {
        "generated_at": now(),
        "documents": doc_n,
        "chunks": len(all_chunks),
        "sections": len(all_sections),
        "body_len_avg": round(sum(lens) / len(lens), 1),
        "body_len_min": min(lens),
        "body_len_max": max(lens),
        "dup_dropped": stats_all["dup"],
        "short_dropped": stats_all["short"],
    }
    (paths["reports"] / "chunk.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"chunk: docs={doc_n} chunks={len(all_chunks)} sections={len(all_sections)} "
          f"avg={report['body_len_avg']} min={report['body_len_min']} max={report['body_len_max']} "
          f"dup_dropped={stats_all['dup']} short_dropped={stats_all['short']}")
    return report

