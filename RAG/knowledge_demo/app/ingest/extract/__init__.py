from __future__ import annotations

import json
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path, PurePosixPath

from ..config import load_config
from ..state import connect, data_paths, now, set_asset
from .office import extract_docx
from .pdf import extract_pdf
from .text import extract_csv, extract_txt

from .formats import excel, pptx_file, binary_ppt, markdown
KIND_FUNCS = {"xlsx":excel, "xls":excel, "pptx":pptx_file, "ppt":binary_ppt, "md":markdown, "pdf": extract_pdf, "docx": extract_docx, "txt": extract_txt, "csv": extract_csv}


def clean_title(meta_title: str, rel: str) -> str:
    stem = Path(rel).stem
    t = (meta_title or "").strip().replace("\n", " ")
    if t.lower().startswith("microsoft word - "):
        t = t[len("Microsoft Word - "):].strip()
    if t and 2 <= len(t) <= 120 and "\ufffd" not in t and t.lower() not in {"untitled", "无标题"}:
        return t
    return stem


def _sniff(abs_path: str, kind: str) -> str:
    """按文件头魔数修正类型：语料里有 3 个扩展名是 .txt、实际是 PDF 的文件。"""
    try:
        with open(abs_path, "rb") as f:
            head = f.read(8)
    except Exception:
        return kind
    if head.startswith(b"%PDF-"):
        return "pdf"
    if head.startswith(b"PK\x03\x04") and kind == "docx":
        return "docx"
    return kind


# 根据格式分派解析器，并为不同格式统一文档标题、分类及来源信息。
def extract_asset(cfg: dict, row) -> dict:
    kind = row["kind"]
    abs_path = str(cfg["paths"]["source_root"] / row["rel_path"])
    real_kind = _sniff(abs_path, kind)
    func = KIND_FUNCS.get(real_kind)
    if func is None:
        raise ValueError(f"unsupported kind: {kind}")
    res = func(abs_path, cfg) if real_kind == "pdf" else func(abs_path)
    rel = row["rel_path"]
    parent = str(PurePosixPath(rel).parent)
    category = "" if parent in (".", "") else parent
    title = clean_title(res.get("meta", {}).get("meta_title", ""), rel)
    return {
        "doc_id": row["doc_id"],
        "rel_path": rel,
        "kind": real_kind,
        "title": title,
        "category": category,
        "pages": res.get("pages", []),
        "rows": res.get("rows", []),
        "warnings": res.get("warnings", []),
        "meta": res.get("meta", {}),
    }


def _stats(result: dict) -> dict:
    pages = result.get("pages") or []
    blocks = sum(len(p.get("blocks", [])) for p in pages)
    chars = sum(len(b.get("text", "")) for p in pages for b in p.get("blocks", []))
    ocr_pages = sum(1 for p in pages if p.get("ocr"))
    tables = sum(1 for p in pages for b in p.get("blocks", []) if b.get("type") == "table")
    if result.get("rows"):
        chars += sum(len(c) for r in result["rows"] for c in r)
    return {
        "pages": len(pages) if pages else (1 if result.get("rows") else 0),
        "blocks": blocks,
        "chars": chars,
        "ocr_pages": ocr_pages,
        "tables": tables,
        "warnings": len(result.get("warnings", [])),
    }


# 将单份文档的解析结果或异常打包返回，由调用方统一写入文件和台账。
def _do_extract(cfg: dict, row: dict) -> dict:
    try:
        result = extract_asset(cfg, row)
        stats = _stats(result)
        result["stats"] = stats
        result["extracted_at"] = now()
        return {"ok": True, "doc_id": row["doc_id"], "rel": row["rel_path"],
                "kind": result["kind"], "result": result, "stats": stats}
    except Exception as exc:
        return {"ok": False, "doc_id": row["doc_id"], "rel": row["rel_path"],
                "error": f"{type(exc).__name__}: {exc}"[:1000]}


def _worker(job: tuple[dict, dict]) -> dict:
    cfg, row = job
    return _do_extract(cfg, row)


# 只处理符合当前状态的文档，避免增量发布时重复解析未变的原件。
def run_extract(cfg: dict | None = None, only: str | None = None, retry_failed: bool = True,
                workers: int | None = None) -> dict:
    cfg = cfg or load_config()
    conn = connect(cfg)
    paths = data_paths(cfg)
    if workers is None:
        workers = int(cfg.get("extract", {}).get("workers", 4))
    statuses = ["scanned"] + (["failed"] if retry_failed else [])
    marks = ",".join("?" * len(statuses))
    rows = conn.execute(
        f"SELECT * FROM assets WHERE status IN ({marks}) ORDER BY rel_path", statuses
    ).fetchall()
    if only:
        rows = [r for r in rows if only in r["rel_path"] or only == r["doc_id"]]
    jobs = [(cfg, dict(r)) for r in rows]

    ok, failed = 0, []
    totals = {"ocr_pages": 0, "tables": 0, "warnings": 0}

    def handle(out: dict):
        nonlocal ok
        doc_id, rel = out["doc_id"], out["rel"]
        if out["ok"]:
            stats, result = out["stats"], out["result"]
            (paths["extracted"] / f"{doc_id}.json").write_text(
                json.dumps(result, ensure_ascii=False), encoding="utf-8")
            set_asset(conn, doc_id, status="extracted", pages=stats["pages"],
                      kind=out.get("kind") or "pdf", title=result["title"],
                      category=result["category"], error=None,
                      metrics=json.dumps(stats, ensure_ascii=False))
            conn.commit()
            ok += 1
            for k in totals:
                totals[k] += stats.get(k, 0)
            print(f"[ok]  {rel} | pages={stats['pages']} blocks={stats['blocks']} "
                  f"chars={stats['chars']} ocr_pages={stats['ocr_pages']} tables={stats['tables']} "
                  f"warn={stats['warnings']}", flush=True)
        else:
            err = out["error"]
            set_asset(conn, doc_id, status="failed", error=err)
            conn.commit()
            failed.append({"rel_path": rel, "error": err})
            print(f"[FAIL] {rel} | {err}", flush=True)

    if workers > 1 and len(jobs) > 1:
        with ProcessPoolExecutor(max_workers=workers) as pool:
            futures = [pool.submit(_worker, j) for j in jobs]
            for fut in as_completed(futures):
                try:
                    handle(fut.result())
                except Exception as exc:
                    handle({"ok": False, "doc_id": "?", "rel": "?",
                            "error": f"worker crashed: {type(exc).__name__}: {exc}"})
    else:
        for j in jobs:
            handle(_do_extract(*j))

    report = {
        "generated_at": now(),
        "processed": len(rows),
        "ok": ok,
        "failed": failed,
        "totals": totals,
    }
    (paths["reports"] / "extract.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"extract: ok={ok} failed={len(failed)} ocr_pages={totals['ocr_pages']} "
          f"tables={totals['tables']}")
    return report
