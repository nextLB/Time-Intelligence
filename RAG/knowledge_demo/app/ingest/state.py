from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path

from .config import load_config, data_dir

SCHEMA = """
CREATE TABLE IF NOT EXISTS assets (
  doc_id TEXT PRIMARY KEY,
  rel_path TEXT UNIQUE,
  abs_path TEXT,
  ext TEXT,
  kind TEXT,
  size INTEGER,
  sha256 TEXT,
  pages INTEGER,
  title TEXT,
  category TEXT,
  status TEXT,
  error TEXT,
  metrics TEXT,
  updated_at TEXT
);
CREATE TABLE IF NOT EXISTS rejects (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  doc_id TEXT,
  stage TEXT,
  reason TEXT,
  detail TEXT,
  ts TEXT
);
CREATE TABLE IF NOT EXISTS indexed (
  doc_id TEXT PRIMARY KEY,
  chunk_count INTEGER,
  chunks_sha1 TEXT,
  indexed_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_rejects_doc ON rejects(doc_id);
"""


def now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


# 打开当前版本的 SQLite 台账，首次使用时创建文档、拒收和索引记录表。
def connect(cfg: dict | None = None) -> sqlite3.Connection:
    d = data_dir(cfg)
    conn = sqlite3.connect(str(d / "state.sqlite3"))
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    return conn


def set_asset(conn: sqlite3.Connection, doc_id: str, **fields) -> None:
    if not fields:
        return
    fields["updated_at"] = now()
    keys = list(fields)
    sql = "UPDATE assets SET " + ", ".join(f"{k}=?" for k in keys) + " WHERE doc_id=?"
    conn.execute(sql, [fields[k] for k in keys] + [doc_id])


# 保存失败阶段和原因，便于追溯文档在哪一步被拒收。
def add_reject(conn: sqlite3.Connection, doc_id: str, stage: str, reason: str, detail: str = "") -> None:
    conn.execute(
        "INSERT INTO rejects(doc_id, stage, reason, detail, ts) VALUES (?,?,?,?,?)",
        (doc_id, stage, reason, detail[:2000], now()),
    )


def clear_rejects(conn: sqlite3.Connection, doc_id: str, stage: str | None = None) -> None:
    if stage:
        conn.execute("DELETE FROM rejects WHERE doc_id=? AND stage=?", (doc_id, stage))
    else:
        conn.execute("DELETE FROM rejects WHERE doc_id=?", (doc_id,))


def metrics_of(row) -> dict:
    try:
        return json.loads(row["metrics"]) if row["metrics"] else {}
    except Exception:
        return {}


# 只更新本阶段负责的统计字段，保留上游解析和清洗指标。
def merge_metrics(conn: sqlite3.Connection, doc_id: str, **kv) -> dict:
    row = conn.execute("SELECT metrics FROM assets WHERE doc_id=?", (doc_id,)).fetchone()
    m = metrics_of(row) if row else {}
    m.update(kv)
    conn.execute("UPDATE assets SET metrics=?, updated_at=? WHERE doc_id=?",
                 (json.dumps(m, ensure_ascii=False), now(), doc_id))
    return m


# 集中定义版本内的数据文件路径，避免各阶段使用不同的清单。
def data_paths(cfg: dict | None = None) -> dict[str, Path]:
    d = data_dir(cfg)
    return {
        "data": d,
        "extracted": d / "extracted",
        "cleaned": d / "cleaned",
        "reports": d / "reports",
        "chunks": d / "chunks.jsonl",
        "sections": d / "sections.jsonl",
    }
