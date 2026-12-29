from __future__ import annotations

import hashlib
import json
from collections import Counter
from pathlib import Path

from .config import data_dir, load_config
from .state import clear_rejects, connect, data_paths, now

KIND_BY_EXT = {".xlsx":"xlsx", ".xls":"xls", ".pptx":"pptx", ".ppt":"ppt", ".md":"md", ".markdown":"md", ".pdf": "pdf", ".docx": "docx", ".csv": "csv", ".txt": "txt"}


# 分段读取大文件计算内容指纹，避免将整个文件载入内存。
def sha256_file(p: Path, bufsize: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        while True:
            chunk = f.read(bufsize)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


# 相对路径决定文档编号，内容哈希用于识别更新和重复。缺失的旧记录标记为已移除。
def scan(cfg: dict | None = None) -> dict:
    cfg = cfg or load_config()
    root: Path = cfg["paths"]["source_root"]
    if not root.exists():
        raise FileNotFoundError(f"source_root 不存在: {root}")
    files = sorted(p for p in root.rglob("*") if p.is_file())
    conn = connect(cfg)
    prev = {r["doc_id"]: dict(r) for r in conn.execute("SELECT * FROM assets")}

    seen_hash: dict[str, str] = {}
    seen_ids: set[str] = set()
    changes = Counter()

    for p in files:
        rel = p.relative_to(root).as_posix()
        doc_id = hashlib.sha1(rel.encode("utf-8")).hexdigest()[:12]
        ext = p.suffix.lower()
        size = p.stat().st_size
        kind = KIND_BY_EXT.get(ext, "other")
        digest = sha256_file(p)
        seen_ids.add(doc_id)
        old = prev.get(doc_id)
        same = old is not None and old["sha256"] == digest

        if size == 0:
            status, error = "empty", "zero-byte file"
        elif digest in seen_hash:
            status, error = "duplicate", f"duplicate_of:{seen_hash[digest]}"
        else:
            seen_hash[digest] = doc_id
            if old is None or not same or old['status'] in ('removed','duplicate','failed','rejected'):
                status, error = "scanned", None
            else:
                status, error = old["status"] or "scanned", old["error"]

        if same and status not in ("empty", "duplicate"):
            kind = old['kind']
            title, category, pages, metrics = old["title"], old["category"], old["pages"], old["metrics"]
        else:
            title = category = pages = metrics = None

        if old is None:
            changes["new"] += 1
        elif not same:
            changes["changed"] += 1
            clear_rejects(conn, doc_id)
        elif old["status"] != status:
            changes["status_" + status] += 1

        conn.execute(
            """INSERT INTO assets(doc_id, rel_path, abs_path, ext, kind, size, sha256, pages, title, category, status, error, metrics, updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(doc_id) DO UPDATE SET
                 abs_path=excluded.abs_path, ext=excluded.ext, kind=excluded.kind, size=excluded.size,
                 sha256=excluded.sha256, pages=excluded.pages, title=excluded.title, category=excluded.category,
                 status=excluded.status, error=excluded.error, metrics=excluded.metrics, updated_at=excluded.updated_at""",
            (doc_id, rel, str(p), ext, kind, size, digest, pages, title, category, status, error, metrics, now()),
        )

    for doc_id, old in prev.items():
        if doc_id not in seen_ids and old["status"] != "removed":
            conn.execute("UPDATE assets SET status='removed', updated_at=? WHERE doc_id=?", (now(), doc_id))
            changes["removed"] += 1
    conn.commit()

    by_status = {r["status"]: r["n"] for r in conn.execute("SELECT status, COUNT(*) n FROM assets GROUP BY status")}
    by_kind = {r["kind"]: r["n"] for r in conn.execute("SELECT kind, COUNT(*) n FROM assets GROUP BY kind")}
    report = {
        "generated_at": now(),
        "source_root": str(root),
        "total_files": len(files),
        "by_kind": by_kind,
        "by_status": by_status,
        "changes": dict(changes),
    }
    (data_paths(cfg)["reports"] / "scan.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    print(f"scan: {len(files)} files | kind={by_kind}")
    print(f"      status={by_status} | changes={dict(changes) or 'none'}")
    return report
