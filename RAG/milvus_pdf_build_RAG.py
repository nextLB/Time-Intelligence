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


def main():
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


if __name__ == "__main__":
    main()
