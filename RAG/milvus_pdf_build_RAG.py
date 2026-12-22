# ============================================================================
# Milvus 版 PDF 知识库构建 —— 流程梳理（对照 pdf_build_RAG.py）
# 说明：以下为原 Chroma 版的执行流程表，供改写 Milvus 时逐步骤对应。
# ============================================================================
#
# 一、主流程表
# ----------------------------------------------------------------------------
# 步骤        函数 / 行号                       输入 → 输出                  核心逻辑（关键参数）
# ----------  --------------------------------  ---------------------------  ----------------------------------------------
# 0 扫描       main L243-254                     目录 → pdf_files            rglob("*.pdf") + sorted()，根目录
#                                                                             D:\Agent\Datasets\RAG\Documents；
#                                                                             无 PDF 则退出
# 1 加载模型   init_embeddings L122-131          — → embeddings              循环外仅执行一次；
#                                                                             BAAI/bge-small-zh-v1.5，
#                                                                             缓存 D:\Agent\Datasets\RAG\Models，
#                                                                             normalize_embeddings=True
#                                                                             （512 维单位向量）
# 2 连接库     init_vectorstore L136-157         embeddings → vectorstore    循环外仅调用一次；
#                                                                             PersistentClient 打开 chroma_db，
#                                                                             get_or_create_collection("rag_docs")，
#                                                                             绑定 embedding_function；
#                                                                             不写数据，仅打印已有条数
# 3 读取 PDF   read_ordinary_pdf L29-42          单个 pdf → 页 Document 列表  PyPDFLoader 逐页解析；过滤空页；
#                                                                             全空（扫描版）抛 ValueError；
#                                                                             metadata: source/page/page_label
# 4 切分       run_recursive L59-66               页 Document → chunk          RecursiveCharacterTextSplitter
#                                                                             (size=500, overlap=50)，分隔符
#                                                                             \n\n → \n → 。！？ → 空格 → 字符；
#                                                                             按页独立切，chunk 继承页 metadata
# 5 生成 ID    assign_chunk_ids L105-117         chunks → 带 chunk_id         chunk_{i:04d}_{sha1前16}，
#                                                                              hash 原文
#                                                                              source::p{page}::i{i}::{前50字}；
#                                                                              i 为文件内全局序号
# 6a 重连      add_chunks_to_vectorstore L210    chunks → 同一 collection     每个文件内部再建一次 Chroma 连接
# 6b 查重      同上 L212-214                     ids 列表                     批内 chunk_id 有重复则抛 ValueError
# 6c 查旧      同上 L217-218                     ids → 旧 id 列表             vectorstore.get(ids=ids)["ids"]
# 6d 删旧      同上 L219-220                     旧 ids                       存在则 vectorstore.delete(ids=existing)
#                                                                             （幂等覆盖）
# 6e 嵌入写入  同上 L223                         chunks + ids                 add_documents(documents=chunks, ids=ids)：
#                                                                             自动 embed_documents 向量化 →
#                                                                             存 id/document/embedding/metadata →
#                                                                             自动落盘 chroma_db
# 7 异常处理   main L289-291                     单个文件异常                 捕获后记入 failed_files，继续下一个；
#                                                                             成功则累加 total_chunks
# 8 汇总       main L294-301                     统计结果                     打印成功数 / 失败数及原因 /
#                                                                             总 chunk 数 / 集合总条数
# 9 验证       verify_vectorstore L227-238       query → Top-3                similarity_search_with_score(
#                                                                               "劳保鞋多久更换一次", k=3)；
#                                                                             打印 score（距离，越小越近）、
#                                                                             chunk_id、page、内容前 60 字
#
# 二、线性数据流
# ----------------------------------------------------------------------------
# [配置] → [扫描 *.pdf] → [加载嵌入模型 x1] → [连接 Chroma x1]
#         │
#         │  对每个 PDF 循环（异常隔离，失败不影响后续）
#         │  ───────────────────────────────────────────────
#         │   PDF 文件
#         │      │  PyPDFLoader，逐页
#         │      ▼
#         │   页 Document { source, page, page_label }
#         │      │  Recursive 切分 500/50，逐页独立
#         │      ▼
#         │   chunk Document（继承页 metadata）
#         │      │  assign_chunk_ids → chunk_{i}_{sha1[:16]}
#         │      ▼
#         │   带 chunk_id 的 chunk
#         │      │  重连 collection → 批内查重 → get 旧 id → 有则 delete
#         │      │  embed_documents(512维归一化) → 写入并自动持久化
#         │      ▼
#         │   Chroma rag_docs：{ id, document, embedding, metadata }
#         └───────────────────────────────────────────────
#         │
#         ▼
#     [汇总统计] → [相似度检索 Top-3 抽样验证]
#
# 三、Chroma 中每条记录的字段
# ----------------------------------------------------------------------------
# 字段               示例                    来源
# -----------------  ----------------------  ----------------------------------
# id                 chunk_0003_9f2c...      assign_chunk_ids
# document           chunk 原文（≤500 字）   split_documents
# embedding          512 维 float 向量        embedding_function
#                    （单位长度）
# metadata.source    D:\...\xxx.pdf          PyPDFLoader
# metadata.page      0（0-based，int）        PyPDFLoader
# metadata.page_label "1"（str）             PyPDFLoader
# metadata.chunk_id  同 id                   assign_chunk_ids
# ============================================================================


import hashlib
from pathlib import Path

from langchain_community.document_loaders import PyPDFLoader
from langchain_core.documents import Document
from langchain_text_splitters import RecursiveCharacterTextSplitter


# ============================ 1 加载模型 ============================

def load_embedding_model(model_path: str, model_type: str):
    """加载本地向量模型，返回 embedding function（对应 Chroma 版的“# 1 加载模型”）。

    参数:
        model_path: 向量模型所在的具体路径，例如:
            D:/Agent/Datasets/RAG/Models/models--BAAI--bge-small-zh-v1.5/snapshots/7999e1d3359715c523056ef9478215996d62a620
        model_type: 向量模型类型名称:
            - "sentence_transformer": SentenceTransformerEmbeddingFunction
              （BAAI/bge-small-zh-v1.5 用这个）
            - "bge_m3": BGEM3EmbeddingFunction（dense + sparse 混合）

    返回:
        embedding function 对象:
            ef.dim                      向量维度
            ef.encode_documents(texts)  文档向量
            ef.encode_queries(queries)  查询向量
    """
    model_type = (model_type or "").strip().lower().replace("-", "_")

    if model_type in ("sentence_transformer", "sentence_transformers", "st"):
        from pymilvus.model.dense import SentenceTransformerEmbeddingFunction

        return SentenceTransformerEmbeddingFunction(model_name=model_path)

    if model_type in ("bge_m3", "bgem3"):
        from pymilvus.model.hybrid import BGEM3EmbeddingFunction

        return BGEM3EmbeddingFunction(model_name=model_path)

    raise ValueError(
        f"不支持的向量模型类型: {model_type!r}，"
        "当前支持: sentence_transformer / bge_m3"
    )


# ============================ 2 连接向量库 ============================

MILVUS_URI = "http://localhost:19530"


def init_vectorstore(uri: str = MILVUS_URI):
    """连接 Milvus 服务，返回可用于数据操作的 MilvusClient 对象。

    参数:
        uri: Milvus 服务地址，默认本机 WSL 中运行的 Milvus Standalone

    返回:
        MilvusClient 对象，可调用 has_collection / create_collection /
        insert / search / delete 等完成后续操作（本函数不写入任何数据）。
    """
    from pymilvus import MilvusClient

    client = MilvusClient(uri=uri)
    client.list_collections()  # 触发一次实际请求，连接失败会直接抛异常
    return client


# ============================ 3 读取 PDF ============================

def read_ordinary_pdf(pdf_path: str | Path) -> list[Document]:
    """读取带文本层的（非扫描版）PDF 文档，逐页返回。"""
    pdf_path = Path(pdf_path).expanduser().resolve()
    if not pdf_path.exists():
        raise FileNotFoundError(f"文件不存在: {pdf_path}")
    if pdf_path.suffix.lower() != ".pdf":
        raise ValueError(f"文件不是 PDF 格式: {pdf_path}")

    loader = PyPDFLoader(str(pdf_path))
    docs: list[Document] = loader.load()
    docs = [d for d in docs if d.page_content and d.page_content.strip()]
    if not docs:
        raise ValueError(f"未提取到文本，可能是扫描版: {pdf_path.name}")
    return docs


# ============================ 4 递归切分 ============================

def run_recursive(docs: list[Document]) -> list[Document]:
    """递归切分：优先按段落切，再按句子、空格、字符逐级降级。"""
    splitter = RecursiveCharacterTextSplitter(
        chunk_size=500,
        chunk_overlap=50,
        separators=["\n\n", "\n", "。", "！", "？", " ", ""],
    )
    return splitter.split_documents(docs)


# ============================ 5 生成 chunk_id ============================

def assign_chunk_ids(chunks: list[Document]) -> list[Document]:
    """
    为每个 chunk 生成唯一、可追溯的 chunk_id，写入 metadata。
    规则: chunk_{全局序号}_{16位hash}，hash 基于 source + page + 内容前 50 字。
    """
    for i, chunk in enumerate(chunks):
        meta = chunk.metadata or {}
        source = meta.get("source", "unknown")
        page = meta.get("page", "na")
        raw = f"{source}::p{page}::i{i}::{chunk.page_content[:50]}"
        digest = hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]
        chunk.metadata["chunk_id"] = f"chunk_{i:04d}_{digest}"
    return chunks


# ============================ 6 写入向量库 ============================

COLLECTION_NAME = "rag_docs"
VECTOR_DIM = 512


def ensure_collection(
    client,
    collection_name: str = COLLECTION_NAME,
    dim: int = VECTOR_DIM,
):
    """确保 collection 存在：不存在则按 schema 建集合 + 索引并 load。"""
    from pymilvus import DataType

    if client.has_collection(collection_name):
        client.load_collection(collection_name)
        return

    schema = client.create_schema(auto_id=False, enable_dynamic_field=False)
    schema.add_field(
        field_name="chunk_id", datatype=DataType.VARCHAR,
        is_primary=True, max_length=64,
    )
    schema.add_field(field_name="vector", datatype=DataType.FLOAT_VECTOR, dim=dim)
    schema.add_field(field_name="document", datatype=DataType.VARCHAR, max_length=65535)
    schema.add_field(field_name="source", datatype=DataType.VARCHAR, max_length=1024)
    schema.add_field(field_name="page", datatype=DataType.INT64)
    schema.add_field(field_name="page_label", datatype=DataType.VARCHAR, max_length=64)

    index_params = client.prepare_index_params()
    index_params.add_index(
        field_name="vector",
        index_type="AUTOINDEX",
        metric_type="COSINE",
    )

    client.create_collection(
        collection_name=collection_name,
        schema=schema,
        index_params=index_params,
    )
    client.load_collection(collection_name)
    print(f"  已创建集合 {collection_name}（dim={dim}, metric=COSINE）")


def add_chunks_to_vectorstore(
    chunks: list[Document],
    embeddings,
    client,
    collection_name: str = COLLECTION_NAME,
):
    """将带 chunk_id 的 chunk 写入 Milvus（幂等）。"""
    ensure_collection(client, collection_name)

    ids = [c.metadata["chunk_id"] for c in chunks]
    if len(ids) != len(set(ids)):
        raise ValueError("chunks 中存在重复的 chunk_id，请检查 assign_chunk_ids 的生成逻辑")

    # 幂等：先删除同 id 的旧记录
    existing = client.get(
        collection_name=collection_name,
        ids=ids,
        output_fields=["chunk_id"],
    )
    existing_ids = [row["chunk_id"] for row in existing]
    if existing_ids:
        client.delete(collection_name=collection_name, ids=existing_ids)
        print(f"  已删除 {len(existing_ids)} 条同 id 旧记录")

    # 向量化 + 组装行数据
    vectors = embeddings.encode_documents([c.page_content for c in chunks])
    rows = []
    for chunk, vec in zip(chunks, vectors):
        meta = chunk.metadata or {}
        rows.append(
            {
                "chunk_id": meta["chunk_id"],
                "vector": vec.tolist() if hasattr(vec, "tolist") else list(vec),
                "document": chunk.page_content,
                "source": str(meta.get("source", "")),
                "page": int(meta.get("page", 0)),
                "page_label": str(meta.get("page_label", "")),
            }
        )

    client.insert(collection_name=collection_name, data=rows)


# ============================ 7 抽样验证 ============================

def verify_vectorstore(
    client,
    embeddings,
    query: str = "劳保鞋多久更换一次",
    k: int = 3,
    collection_name: str = COLLECTION_NAME,
):
    """简单验证：打印集合条数，并做一次相似度检索看召回结果。

    注意：集合用的是 COSINE 距离度量，score 越大表示越相似。
    """
    if not client.has_collection(collection_name):
        print(f"  集合 {collection_name} 不存在，无法验证")
        return

    client.load_collection(collection_name)
    stats = client.get_collection_stats(collection_name)
    print(f"  当前集合内向量条数: {stats.get('row_count')}")

    qvec = embeddings.encode_queries([query])[0]
    results = client.search(
        collection_name=collection_name,
        data=[qvec.tolist() if hasattr(qvec, "tolist") else list(qvec)],
        limit=k,
        output_fields=["chunk_id", "document", "page", "page_label"],
    )

    print(f'  检索 "{query}" 的 Top-{k} 结果:')
    hits = results[0] if results else []
    for i, hit in enumerate(hits, start=1):
        entity = hit.get("entity", {})
        content = entity.get("document", "") or ""
        preview = content[:60].replace("\n", " ")
        print(
            f"    {i}. score={hit.get('distance', 0.0):.4f} | "
            f"{entity.get('chunk_id')} | page={entity.get('page')} | {preview}..."
        )


def main():
    # 指定要扫描的根文件夹（会递归搜索所有子目录下的 .pdf）
    pdf_root = Path(r"D:\Agent\Datasets\RAG\Documents")

    if not pdf_root.exists():
        raise FileNotFoundError(f"文件夹不存在: {pdf_root}")

    pdf_files = sorted(pdf_root.rglob("*.pdf"))
    print(f"在 {pdf_root} 下找到 {len(pdf_files)} 个 PDF 文件\n")
    if not pdf_files:
        raise SystemExit("未找到任何 PDF 文件，请检查路径")

    model_path = (
        r"D:\Agent\Datasets\RAG\Models\models--BAAI--bge-small-zh-v1.5"
        r"\snapshots\7999e1d3359715c523056ef9478215996d62a620"
    )
    model_type = "sentence_transformer"

    print(f"加载向量模型: {model_path}")
    ef = load_embedding_model(model_path, model_type)

    print(f"模型类型: {type(ef).__name__}")
    print(f"向量维度: {ef.dim}")

    vecs = ef.encode_documents(["劳保鞋多久更换一次"])
    print(f"文档向量: 条数={len(vecs)}, shape={vecs[0].shape}")
    print(f"前 5 维: {vecs[0][:5]}")

    q = ef.encode_queries(["劳保鞋多久更换一次"])
    print(f"查询向量: shape={q[0].shape}")
    print("模型加载与向量化测试通过")

    print(f"\n连接 Milvus: {MILVUS_URI}")
    client = init_vectorstore()
    print(f"Milvus 连接成功，现有集合: {client.list_collections()}")
    print("向量库连接测试通过")

    # 3) 循环内：逐个 PDF 处理
    total_chunks = 0
    success_files: list[str] = []
    failed_files: list[tuple[str, str]] = []

    for idx, pdf_file in enumerate(pdf_files, start=1):
        print(f"===== [{idx}/{len(pdf_files)}] {pdf_file.name} =====")
        try:
            # 读取
            docs = read_ordinary_pdf(pdf_file)
            # 递归切分
            chunks = run_recursive(docs)
            # 分配 chunk_id
            chunks = assign_chunk_ids(chunks)
            print(f"  页数: {len(docs)}，chunk 数: {len(chunks)}")

            # 写入向量库（函数内部会先按 chunk_id 删除旧记录，保证幂等）
            add_chunks_to_vectorstore(chunks, ef, client)

            total_chunks += len(chunks)
            success_files.append(pdf_file.name)
        except Exception as e:
            print(f"  处理失败: {e}")
            failed_files.append((pdf_file.name, str(e)))
        print()

    client.flush(COLLECTION_NAME)

    # 4) 汇总
    print("===== 汇总 =====")
    print(f"成功: {len(success_files)} 个文件，共写入 {total_chunks} 个 chunk")
    if failed_files:
        print(f"失败: {len(failed_files)} 个文件")
        for name, err in failed_files:
            print(f"  - {name}: {err}")
    stats = client.get_collection_stats(COLLECTION_NAME)
    print(f"当前集合内向量条数: {stats.get('row_count')}")

    # 5) 抽样验证
    print("\n验证写入结果...")
    verify_vectorstore(client, ef)
    print("\n完成。")


if __name__ == "__main__":
    main()
