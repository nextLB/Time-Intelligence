"""RAG 独立测试脚本：不依赖、不修改 Agent 原代码。

直接用「bge-small-zh-v1.5 真实查询向量」在 Chroma 与 PostgreSQL(pgvector)
两边各检索一次，核对：
  1. PG 里 rag_docs 集合的条数、向量维度、HNSW 索引是否正常；
  2. 同一问题在 Chroma / pgvector 两侧 top-k 命中是否一致（排序/重合度）；
  3. langchain_postgres.PGVector 的 similarity_search_with_score 路径可用
     （即后续 RAG.py 切后端时实际走的调用）；
  4. 顺带打印两边的检索耗时。

用法（仓库根目录，conda Agent 环境）：
    python scripts/rag_pg_smoke.py
    python scripts/rag_pg_smoke.py --query "外来人员来访要办什么手续" --query "机载激光雷达参数"
    python scripts/rag_pg_smoke.py -k 6 --pg-dsn postgresql://agent:agent_harness_local@127.0.0.1:5432/agent_harness
"""

from __future__ import annotations

import argparse
import os
import sys
import time

os.environ.setdefault("HF_HUB_OFFLINE", "1")
os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")

DEFAULT_CHROMA_DIR = r"D:\Agent\Datasets\RAG\chroma_db"
DEFAULT_MODEL_DIR = r"D:\Agent\Datasets\RAG\Models"
DEFAULT_PG_DSN = "postgresql://agent:agent_harness_local@127.0.0.1:5432/agent_harness"
DEFAULT_COLLECTION = "rag_docs"
EMBED_MODEL = "BAAI/bge-small-zh-v1.5"
EMBED_DIM = 512

DEFAULT_QUERIES = [
    "外来人员来访登记流程",
    "无人机 激光雷达 技术参数",
    "办公用品采购审批流程",
    "四足机器人 产品参数",
    "森林气象站 传感器 参数",
]


def _short(text: str, n: int = 34) -> str:
    return " ".join((text or "").split())[:n]


class _LocalEmbeddings:
    """把本地 SentenceTransformer 包装成 PGVector 需要的 Embeddings 接口。"""

    def __init__(self, model):
        self._model = model

    def embed_documents(self, texts):
        vecs = self._model.encode(list(texts), normalize_embeddings=True)
        return [v.tolist() for v in vecs]

    def embed_query(self, text):
        return self._model.encode([text], normalize_embeddings=True)[0].tolist()


def load_model():
    from sentence_transformers import SentenceTransformer

    print(f"[model] 加载 {EMBED_MODEL}（cache={DEFAULT_MODEL_DIR}，离线）...")
    t = time.monotonic()
    model = SentenceTransformer(EMBED_MODEL, cache_folder=DEFAULT_MODEL_DIR)
    print(f"[model] 加载完成，{time.monotonic() - t:.1f}s")
    return model


def pg_info(dsn: str, collection: str) -> dict:
    import psycopg

    info = {"collection": collection}
    with psycopg.connect(dsn) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT uuid FROM langchain_pg_collection WHERE name=%s", (collection,))
            row = cur.fetchone()
            if row is None:
                raise SystemExit(f"[pg] 找不到 collection={collection}（是否已执行迁移脚本？）")
            coll_uuid = row[0]
            info["uuid"] = coll_uuid
            cur.execute("SELECT count(*) FROM langchain_pg_embedding WHERE collection_id=%s", (coll_uuid,))
            info["count"] = cur.fetchone()[0]
            cur.execute("SELECT DISTINCT vector_dims(embedding) FROM langchain_pg_embedding WHERE collection_id=%s", (coll_uuid,))
            info["dims"] = [r[0] for r in cur.fetchall()]
            cur.execute(
                "SELECT indexname FROM pg_indexes WHERE tablename='langchain_pg_embedding' "
                "AND indexdef ILIKE '%hnsw%'"
            )
            info["hnsw_index"] = [r[0] for r in cur.fetchall()]
    return info


def pg_search(dsn: str, coll_uuid: str, qvec: list[float], k: int):
    """直接用 SQL 做 pgvector 余弦距离检索，返回 [(id, distance)]。"""
    import psycopg

    vec = "[" + ",".join(f"{x:.8f}" for x in qvec) + "]"
    sql = (
        "SELECT id, embedding <=> %s::vector AS dist "
        "FROM langchain_pg_embedding WHERE collection_id = %s "
        "ORDER BY embedding <=> %s::vector LIMIT %s"
    )
    with psycopg.connect(dsn) as conn:
        with conn.cursor() as cur:
            cur.execute(sql, (vec, coll_uuid, vec, k))
            return [(r[0], float(r[1])) for r in cur.fetchall()]


def main() -> int:
    parser = argparse.ArgumentParser(description="RAG 独立测试：Chroma vs pgvector")
    parser.add_argument("--query", action="append", default=None, help="自定义查询，可重复传")
    parser.add_argument("-k", type=int, default=6, help="top-k，默认 6")
    parser.add_argument("--chroma-dir", default=os.getenv("CHROMA_DIR", DEFAULT_CHROMA_DIR))
    parser.add_argument("--pg-dsn", default=os.getenv("PG_DSN", DEFAULT_PG_DSN))
    parser.add_argument("--collection", default=DEFAULT_COLLECTION)
    parser.add_argument("--no-doc", action="store_true", help="不打印命中文档摘要")
    args = parser.parse_args()
    queries = args.query or DEFAULT_QUERIES

    # ---------- 1. PG 基础检查 ----------
    info = pg_info(args.pg_dsn, args.collection)
    print(f"[pg] collection={info['collection']} count={info['count']} dims={info['dims']} hnsw={info['hnsw_index']}")
    if info["dims"] != [EMBED_DIM]:
        print("[pg] FAIL: 向量维度不是 512")
        return 1
    if not info["hnsw_index"]:
        print("[pg] WARN: 未发现 HNSW 索引")

    # ---------- 2. 加载向量库对象与模型 ----------
    import chromadb
    from langchain_postgres import PGVector

    ch_client = chromadb.PersistentClient(path=args.chroma_dir)
    ch_col = ch_client.get_collection(args.collection)
    print(f"[chroma] collection={args.collection} count={ch_col.count()} dir={args.chroma_dir}")

    model = load_model()
    pg_store = PGVector(
        embeddings=_LocalEmbeddings(model),
        connection=args.pg_dsn,
        embedding_length=EMBED_DIM,
        collection_name=args.collection,
        pre_delete_collection=False,
        use_jsonb=True,
    )

    # ---------- 3. 逐条查询对比 ----------
    all_ok = True
    overlaps: list[int] = []
    order_same = 0
    for qi, q in enumerate(queries, 1):
        t0 = time.monotonic()
        qvec = model.encode([q], normalize_embeddings=True)[0].tolist()
        embed_ms = (time.monotonic() - t0) * 1000

        t0 = time.monotonic()
        pg_rows = pg_search(args.pg_dsn, info["uuid"], qvec, args.k)
        pg_ms = (time.monotonic() - t0) * 1000
        pg_ids = [r[0] for r in pg_rows]

        t0 = time.monotonic()
        ch_res = ch_col.query(query_embeddings=[qvec], n_results=args.k, include=["documents", "metadatas"])
        ch_ms = (time.monotonic() - t0) * 1000
        ch_ids = ch_res["ids"][0]

        t0 = time.monotonic()
        lc_res = pg_store.similarity_search_with_score(q, k=args.k)
        lc_ms = (time.monotonic() - t0) * 1000
        lc_ids = [d.metadata.get("chunk_id") for d, _ in lc_res]

        overlap = len(set(pg_ids) & set(ch_ids))
        overlaps.append(overlap)
        same = pg_ids == ch_ids
        same_lc = lc_ids == pg_ids
        if same:
            order_same += 1
        if overlap < max(1, args.k - 2) or not same_lc:
            all_ok = False

        print(f"\n[{qi}] Q: {q}  (embed {embed_ms:.0f}ms | pgSQL {pg_ms:.0f}ms | chroma {ch_ms:.0f}ms | PGVector {lc_ms:.0f}ms)")
        print(f"    top-{args.k} 重合 {overlap}/{args.k}；SQL 与 Chroma 排序{'完全一致' if same else '有差异'}；PGVector 类调用与 SQL {'一致' if same_lc else '不一致'}")
        for rank in range(args.k):
            pid, pdist = pg_rows[rank] if rank < len(pg_rows) else ("-", float("nan"))
            meta = lc_res[rank][0].metadata if rank < len(lc_res) else {}
            src = os.path.basename(str(meta.get("source", "")))[:26]
            mark = "✔" if rank < len(ch_ids) and ch_ids[rank] == pid else "≠"
            if args.no_doc:
                print(f"    {mark} #{rank + 1} {pid}  cos={pdist:.4f}  {src}")
            else:
                print(f"    {mark} #{rank + 1} {pid}  cos={pdist:.4f}  {src}  | {_short(lc_res[rank][0].page_content if rank < len(lc_res) else '')}")

    avg = sum(overlaps) / len(overlaps)
    print("\n================ 汇总 ================")
    print(f"查询数={len(queries)}  top-k={args.k}  平均 top-k 重合={avg:.2f}/{args.k}  排序完全一致={order_same}/{len(queries)}")
    print("结论:", "PASS ✅（pgvector 检索与 Chroma 一致，PGVector 调用路径正常）" if all_ok and avg >= args.k - 1 else "CHECK ⚠️（有差异，请看上面 ≠ 标记）")
    return 0 if all_ok and avg >= args.k - 1 else 1


if __name__ == "__main__":
    sys.exit(main())
