"""把本地 Chroma 向量库（rag_docs）迁移到 PostgreSQL + pgvector。

迁移对象：
    Chroma 持久化目录（默认 D:\\Agent\\Datasets\\RAG\\chroma_db）
      collection = rag_docs（512 维，bge-small-zh-v1.5，归一化向量，L2 距离）
    → PostgreSQL 库（默认 postgresql://agent@127.0.0.1:5432/agent_harness）
      PGVector 的 langchain_pg_collection / langchain_pg_embedding 两张表
      自动建 HNSW 索引（vector_cosine_ops, m=16, ef_construction=64）

用法（在仓库根目录、conda Agent 环境执行）：
    python scripts/migrate_chroma_to_pg.py            # 迁移 + 自动校验（可重复执行，按 chunk_id upsert）
    python scripts/migrate_chroma_to_pg.py --dry-run  # 只读取 Chroma 并做统计/校验，不写库
    python scripts/migrate_chroma_to_pg.py --recreate # 删除目标 collection 后重新全量迁移
    python scripts/migrate_chroma_to_pg.py --verify-only  # 只做源/目标比对

参数也可用环境变量提供：
    CHROMA_DIR   PG_DSN   CHROMA_COLLECTION   PG_COLLECTION
"""

from __future__ import annotations

import argparse
import math
import os
import random
import sys
import time
from typing import Any

DEFAULT_CHROMA_DIR = r"D:\Agent\Datasets\RAG\chroma_db"
DEFAULT_CHROMA_COLLECTION = "rag_docs"
DEFAULT_PG_COLLECTION = "rag_docs"
DEFAULT_PG_DSN = "postgresql://agent:agent_harness_local@127.0.0.1:5432/agent_harness"
EMBED_DIM = 512
HNSW_INDEX_SQL = (
    "CREATE INDEX IF NOT EXISTS idx_langchain_pg_embedding_hnsw "
    "ON langchain_pg_embedding USING hnsw (embedding vector_cosine_ops) "
    "WITH (m = 16, ef_construction = 64)"
)


class _NoEmbeddings:
    """占位嵌入器：迁移只写预计算向量，不会调用 embed_*。"""

    def embed_documents(self, texts):
        raise RuntimeError("migrate 脚本不应调用 embed_documents")

    def embed_query(self, text):
        raise RuntimeError("migrate 脚本不应调用 embed_query")


def load_chroma(chroma_dir: str, collection: str, batch_size: int = 1000) -> list[dict]:
    """读取 Chroma 中全部记录，返回 [{id, document, metadata, embedding}]。"""
    import chromadb

    client = chromadb.PersistentClient(path=chroma_dir)
    col = client.get_collection(collection)
    total = col.count()
    print(f"[chroma] collection={collection} count={total} dir={chroma_dir}")

    records: dict[str, dict] = {}
    nul_fixed = 0
    offset = 0
    while offset < total:
        res = col.get(
            limit=batch_size,
            offset=offset,
            include=["documents", "metadatas", "embeddings"],
        )
        ids = res["ids"]
        if not ids:
            break
        docs = res["documents"]
        metas = res["metadatas"]
        embs = res["embeddings"]
        for i, rid in enumerate(ids):
            emb = embs[i]
            if hasattr(emb, "tolist"):
                emb = emb.tolist()
            if len(emb) != EMBED_DIM:
                raise ValueError(f"向量维度异常：id={rid} dim={len(emb)}")
            if any((not math.isfinite(float(x))) for x in emb):
                raise ValueError(f"向量含 NaN/Inf：id={rid}")

            # PostgreSQL 的 text/jsonb 不接受 NUL(0x00) 字节，PDF 抽取文本里偶有，
            # 入 PG 前必须清掉（Chroma 原库不动）。
            doc_text = docs[i] or ""
            if "\x00" in doc_text:
                nul_fixed += 1
                doc_text = doc_text.replace("\x00", "")

            meta: dict[str, Any] = {}
            for k, v in dict(metas[i] or {}).items():
                if v is None:
                    continue
                if isinstance(v, str) and "\x00" in v:
                    v = v.replace("\x00", "")
                meta[k] = v

            records[rid] = {
                "id": rid,
                "document": doc_text,
                "metadata": meta,
                "embedding": [float(x) for x in emb],
            }
        offset += len(ids)

    if nul_fixed:
        print(f"[chroma] 清理含 NUL(0x00) 的文档文本 {nul_fixed} 条（仅入 PG 前去 NUL，Chroma 原库未动）")

    if len(records) != total:
        raise RuntimeError(
            f"Chroma 分页读取数量不一致：count={total} 实际读取唯一={len(records)}"
        )

    # 归一化检查（正常应全部≈1.0；L2 与 cosine 排序等价的前提）
    sample = next(iter(records.values()))
    norm = math.sqrt(sum(x * x for x in sample["embedding"]))
    print(f"[chroma] 读取完成：{len(records)} 条，dim={EMBED_DIM}，样例向量 L2 范数={norm:.4f}")
    return list(records.values())


def ensure_pgvector(records: list[dict], dsn: str, collection: str, recreate: bool):
    """初始化 PGVector 表并写入记录（按 id upsert）。"""
    from langchain_postgres import PGVector

    store = PGVector(
        embeddings=_NoEmbeddings(),
        connection=dsn,
        embedding_length=EMBED_DIM,
        collection_name=collection,
        pre_delete_collection=recreate,
        use_jsonb=True,
    )

    batch_size = 500
    started = time.monotonic()
    for start in range(0, len(records), batch_size):
        batch = records[start:start + batch_size]
        store.add_embeddings(
            texts=[r["document"] for r in batch],
            embeddings=[r["embedding"] for r in batch],
            metadatas=[r["metadata"] for r in batch],
            ids=[r["id"] for r in batch],
        )
        done = min(start + batch_size, len(records))
        print(f"[pg] 已写入 {done}/{len(records)}")
    print(f"[pg] 写入完成，耗时 {time.monotonic() - started:.1f}s")
    return store


def create_hnsw_index(dsn: str) -> None:
    import psycopg

    with psycopg.connect(dsn, autocommit=True) as conn:
        with conn.cursor() as cur:
            cur.execute(HNSW_INDEX_SQL)
            cur.execute("ANALYZE langchain_pg_embedding")
    print("[pg] HNSW 索引就绪（vector_cosine_ops, m=16, ef_construction=64）")


def verify(records: list[dict], dsn: str, chroma_dir: str, chroma_collection: str, pg_collection: str) -> bool:
    """校验数量、维度、元数据一致性与最近邻排序一致性。"""
    import chromadb
    import psycopg

    ok = True
    with psycopg.connect(dsn) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT uuid FROM langchain_pg_collection WHERE name = %s",
                (pg_collection,),
            )
            row = cur.fetchone()
            if row is None:
                print(f"[verify] FAIL: PG 中找不到 collection={pg_collection}")
                return False
            coll_uuid = row[0]

            cur.execute(
                "SELECT count(*) FROM langchain_pg_embedding WHERE collection_id = %s",
                (coll_uuid,),
            )
            pg_count = cur.fetchone()[0]
            print(f"[verify] 条数：chroma={len(records)} pg={pg_count}")
            if pg_count != len(records):
                ok = False
                print("[verify] FAIL: 条数不一致")

            cur.execute(
                "SELECT DISTINCT vector_dims(embedding) FROM langchain_pg_embedding WHERE collection_id = %s",
                (coll_uuid,),
            )
            dims = [r[0] for r in cur.fetchall()]
            print(f"[verify] 向量维度集合：{dims}")
            if dims != [EMBED_DIM]:
                ok = False
                print("[verify] FAIL: 维度不是 512")

            # 随机抽样 10 条，逐条比对文本与元数据
            rng = random.Random(42)
            sample = rng.sample(records, 10)
            meta_mismatch = 0
            for r in sample:
                cur.execute(
                    "SELECT document, cmetadata FROM langchain_pg_embedding WHERE id = %s AND collection_id = %s",
                    (r["id"], coll_uuid),
                )
                got = cur.fetchone()
                if got is None:
                    meta_mismatch += 1
                    print(f"[verify] FAIL: PG 缺少 id={r['id']}")
                    continue
                if (got[0] or "") != r["document"]:
                    meta_mismatch += 1
                    print(f"[verify] FAIL: 文本不一致 id={r['id']}")
                pg_meta = got[1] or {}
                ch_meta = {k: v for k, v in r["metadata"].items() if v is not None}
                if pg_meta != ch_meta:
                    # 只打印差异键，避免刷屏
                    diff_keys = sorted(set(pg_meta) ^ set(ch_meta)) + [
                        k for k in set(pg_meta) & set(ch_meta) if pg_meta[k] != ch_meta[k]
                    ]
                    meta_mismatch += 1
                    print(f"[verify] FAIL: 元数据不一致 id={r['id']} keys={diff_keys}")
            print(f"[verify] 抽样 10 条文本/元数据比对：不一致 {meta_mismatch} 条")
            if meta_mismatch:
                ok = False

    # 最近邻排序一致性：用 20 条随机记录的原始向量当查询向量
    client = chromadb.PersistentClient(path=chroma_dir)
    ch_col = client.get_collection(chroma_collection)
    rng = random.Random(7)
    query_records = rng.sample(records, min(20, len(records)))
    top_k = 10
    overlaps: list[int] = []
    with psycopg.connect(dsn) as conn:
        with conn.cursor() as cur:
            for q in query_records:
                vec_literal = "[" + ",".join(f"{x:.8f}" for x in q["embedding"]) + "]"
                cur.execute(
                    "SELECT id FROM langchain_pg_embedding WHERE collection_id = %s "
                    "ORDER BY embedding <=> %s::vector LIMIT %s",
                    (coll_uuid, vec_literal, top_k),
                )
                pg_ids = [r[0] for r in cur.fetchall()]
                ch_res = ch_col.query(
                    query_embeddings=[q["embedding"]],
                    n_results=top_k,
                    include=["metadatas"],
                )
                ch_ids = ch_res["ids"][0]
                overlap = len(set(pg_ids) & set(ch_ids))
                overlaps.append(overlap)

    avg_overlap = sum(overlaps) / len(overlaps)
    min_overlap = min(overlaps)
    print(f"[verify] top-{top_k} 最近邻重合：平均 {avg_overlap:.1f}/{top_k}，最低 {min_overlap}/{top_k}（20 条查询向量）")
    if avg_overlap < 8.0:
        ok = False
        print("[verify] FAIL: 最近邻排序差异过大")
    return ok


def main() -> int:
    parser = argparse.ArgumentParser(description="Chroma rag_docs -> PostgreSQL pgvector 迁移")
    parser.add_argument("--chroma-dir", default=os.getenv("CHROMA_DIR", DEFAULT_CHROMA_DIR))
    parser.add_argument("--chroma-collection", default=os.getenv("CHROMA_COLLECTION", DEFAULT_CHROMA_COLLECTION))
    parser.add_argument("--pg-dsn", default=os.getenv("PG_DSN", DEFAULT_PG_DSN))
    parser.add_argument("--pg-collection", default=os.getenv("PG_COLLECTION", DEFAULT_PG_COLLECTION))
    parser.add_argument("--recreate", action="store_true", help="先删除目标 collection 再全量迁移")
    parser.add_argument("--dry-run", action="store_true", help="只读 Chroma 统计，不写 PG")
    parser.add_argument("--verify-only", action="store_true", help="只做校验，不写入")
    args = parser.parse_args()

    # 密码不进历史：打印 DSN 时打码
    masked = args.pg_dsn
    if "://" in masked and "@" in masked:
        scheme_user, rest = masked.split("://", 1)
        cred, host = rest.split("@", 1)
        user = cred.split(":", 1)[0]
        masked = f"{scheme_user}://{user}:***@{host}"
    print(f"[info] chroma_dir={args.chroma_dir} pg_dsn={masked}")

    records = load_chroma(args.chroma_dir, args.chroma_collection)

    if args.dry_run:
        print("[dry-run] 仅读取 Chroma，未写 PG。")
        return 0

    if not args.verify_only:
        ensure_pgvector(records, args.pg_dsn, args.pg_collection, recreate=args.recreate)
        create_hnsw_index(args.pg_dsn)

    ok = verify(records, args.pg_dsn, args.chroma_dir, args.chroma_collection, args.pg_collection)
    print("\n结果:", "PASS ✅" if ok else "FAIL ❌")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
