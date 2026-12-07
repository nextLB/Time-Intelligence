import hashlib
import os
from pathlib import Path
from typing import Union

from langchain_community.document_loaders import PyPDFLoader
from langchain_core.documents import Document
from langchain_text_splitters import (
    CharacterTextSplitter,
    RecursiveCharacterTextSplitter,
    MarkdownHeaderTextSplitter,
)


# 相关模型下载完毕后可开启下面的，若没下载则注释掉
# 强制 HuggingFace 生态完全离线，只读本地缓存，杜绝一切联网尝试
os.environ["HF_HUB_OFFLINE"] = "1"
os.environ["TRANSFORMERS_OFFLINE"] = "1"

# ============================ 全局配置 ============================
MODEL_CACHE_DIR = r"D:\Agent\Datasets\RAG\Models"
EMBED_MODEL_NAME = "BAAI/bge-small-zh-v1.5"
CHROMA_DIR = r"D:\Agent\Datasets\RAG\chroma_db"
COLLECTION_NAME = "rag_docs"


# ============================ 文档读取 ============================

def read_ordinary_pdf(pdf_path: Union[str, Path]) -> list[Document]:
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


# ============================ 各种切分策略（封装保留） ============================

def run_fixed_length(docs: list[Document]) -> list[Document]:
    """固定长度切分：chunk_overlap=0，块与块之间不重叠。"""
    splitter = CharacterTextSplitter(chunk_size=500, chunk_overlap=0, separator="\n")
    return splitter.split_documents(docs)


def run_sliding_window(docs: list[Document]) -> list[Document]:
    """滑动窗口切分：chunk_overlap > 0，相邻块保留重叠内容。"""
    splitter = CharacterTextSplitter(chunk_size=500, chunk_overlap=100, separator="\n")
    return splitter.split_documents(docs)


def run_recursive(docs: list[Document]) -> list[Document]:
    """递归切分：优先按段落切，再按句子、空格、字符逐级降级。"""
    splitter = RecursiveCharacterTextSplitter(
        chunk_size=500,
        chunk_overlap=50,
        separators=["\n\n", "\n", "。", "！", "？", " ", ""],
    )
    return splitter.split_documents(docs)


def run_semantic(docs: list[Document]) -> list[Document]:
    """语义切分：与向量化共用同一个嵌入模型，保证一致性。"""
    from langchain_experimental.text_splitter import SemanticChunker
    from langchain_huggingface import HuggingFaceEmbeddings

    os.makedirs(MODEL_CACHE_DIR, exist_ok=True)
    embeddings = HuggingFaceEmbeddings(
        model_name=EMBED_MODEL_NAME,
        cache_folder=MODEL_CACHE_DIR,
    )
    splitter = SemanticChunker(
        embeddings,
        breakpoint_threshold_type="percentile",
        breakpoint_threshold_amount=95,
    )
    texts = [d.page_content for d in docs]
    return splitter.create_documents(texts)


def run_structure_aware(docs: list[Document]) -> list[Document]:
    """结构感知切分：先按 Markdown 标题分节，再对超长节递归细分。"""
    full_text = "\n\n".join(d.page_content for d in docs)
    md_text = f"# 双新公司-工作服与劳保鞋管理办法\n\n{full_text}"

    md_splitter = MarkdownHeaderTextSplitter(
        headers_to_split_on=[("#", "h1")],
        strip_headers=False,
    )
    md_docs = md_splitter.split_text(md_text)

    recursive = RecursiveCharacterTextSplitter(chunk_size=500, chunk_overlap=50)
    return recursive.split_documents(md_docs)


# ============================ chunk_id 生成（封装保留） ============================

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


# ============================ 向量模型初始化 ============================

def init_embeddings():
    """初始化嵌入模型，模型缓存到指定目录，后续运行直接复用。"""
    from langchain_huggingface import HuggingFaceEmbeddings

    os.makedirs(MODEL_CACHE_DIR, exist_ok=True)
    return HuggingFaceEmbeddings(
        model_name=EMBED_MODEL_NAME,
        cache_folder=MODEL_CACHE_DIR,
        encode_kwargs={"normalize_embeddings": True},
    )


# ============================ VectorStore 实例初始化（不写数据） ============================

def init_vectorstore(
    embeddings,
    persist_dir: Union[str, Path] = CHROMA_DIR,
    collection_name: str = COLLECTION_NAME,
):
    """
    初始化（连接到）Chroma 持久化向量库，返回 Chroma 实例。

    注意：这里只做“连接/创建空集合”，不会写入任何向量。
    真正的写入后续用 vectorstore.add_documents(...) 完成。
    """
    from langchain_chroma import Chroma

    persist_dir = Path(persist_dir).expanduser().resolve()
    persist_dir.mkdir(parents=True, exist_ok=True)

    vectorstore = Chroma(
        collection_name=collection_name,
        embedding_function=embeddings,
        persist_directory=str(persist_dir),
    )
    return vectorstore


# ============================ 保存 md（封装保留，本次主流程不调用） ============================

def save_chunks_to_md(chunks: list[Document], root_dir: Union[str, Path]) -> list[Path]:
    """
    将切分后的 chunk 逐个保存为 Markdown 文件，命名为 1.md、2.md ...
    会先删除 root_dir 下已有的 *.md，避免重复运行残留旧文件。
    """
    root_dir = Path(root_dir).expanduser().resolve()
    root_dir.mkdir(parents=True, exist_ok=True)

    for old in root_dir.glob("*.md"):
        old.unlink()

    saved: list[Path] = []
    for i, chunk in enumerate(chunks, start=1):
        meta = chunk.metadata or {}
        lines = [f"# Chunk {i}", ""]
        lines.append(f"- chunk_id: {meta.get('chunk_id', 'N/A')}")
        lines.append(f"- source: {meta.get('source', 'unknown')}")
        if "page" in meta:
            lines.append(f"- page (0-based): {meta['page']}")
        if "page_label" in meta:
            lines.append(f"- page_label: {meta['page_label']}")
        lines.append(f"- length: {len(chunk.page_content)} chars")
        lines.append("")
        lines.append("---")
        lines.append("")
        lines.append(chunk.page_content)

        md_file = root_dir / f"{i}.md"
        md_file.write_text("\n".join(lines), encoding="utf-8")
        saved.append(md_file)

    print(f"  已保存 {len(saved)} 个 chunk 到 {root_dir}")
    return saved



def add_chunks_to_vectorstore(
    chunks: list[Document],
    embeddings,
    persist_dir: Union[str, Path] = CHROMA_DIR,
    collection_name: str = COLLECTION_NAME,
):
    """
    将带 chunk_id 的 chunk 写入 ChromaDB（幂等）。

    写入前先按 chunk_id 删除已存在的旧记录，避免重复运行导致主键冲突。
    add_documents 内部会调用 embedding 函数，把文本转成向量后存储。
    """
    vectorstore = init_vectorstore(embeddings, persist_dir, collection_name)

    ids = [c.metadata["chunk_id"] for c in chunks]
    if len(ids) != len(set(ids)):
        raise ValueError("chunks 中存在重复的 chunk_id，请检查 assign_chunk_ids 的生成逻辑")

    # 幂等：先删除同 id 的旧记录（不存在的 id 删除是安全的）
    existing = vectorstore.get(ids=ids)["ids"]
    if existing:
        vectorstore.delete(ids=existing)
        print(f"  已删除 {len(existing)} 条同 id 旧记录")

    # 写入（内部会自动做嵌入）
    vectorstore.add_documents(documents=chunks, ids=ids)
    return vectorstore


def verify_vectorstore(vectorstore, query: str = "劳保鞋多久更换一次", k: int = 3):
    """简单验证：打印集合条数，并做一次相似度检索看召回结果。"""
    total = len(vectorstore.get()["ids"])
    print(f"  当前集合内向量条数: {total}")

    results = vectorstore.similarity_search_with_score(query, k=k)
    print(f"  检索 \"{query}\" 的 Top-{k} 结果:")
    for i, (doc, score) in enumerate(results, start=1):
        meta = doc.metadata
        preview = doc.page_content[:60].replace("\n", " ")
        print(f"    {i}. score={score:.4f} | {meta.get('chunk_id')} | "
              f"page={meta.get('page')} | {preview}...")

        
# ============================ 主流程 ============================

if __name__ == "__main__":
    # 指定要扫描的根文件夹（会递归搜索所有子目录下的 .pdf）
    # pdf_root = Path(r"D:\Agent\Datasets\RAG\Documents")
    pdf_root = Path(r"D:\Agent\Datasets\RAG\Documents")

    if not pdf_root.exists():
        raise FileNotFoundError(f"文件夹不存在: {pdf_root}")

    pdf_files = sorted(pdf_root.rglob("*.pdf"))
    print(f"在 {pdf_root} 下找到 {len(pdf_files)} 个 PDF 文件\n")
    if not pdf_files:
        raise SystemExit("未找到任何 PDF 文件，请检查路径")

    # 1) 循环外：初始化嵌入模型（只加载一次，后续所有 PDF 复用）
    print("初始化嵌入模型...")
    embeddings = init_embeddings()
    print(f"  模型: {EMBED_MODEL_NAME}")

    # 2) 循环外：初始化 VectorStore 实例（只连接一次）
    print("\n初始化 VectorStore 实例...")
    vectorstore = init_vectorstore(embeddings)
    print(f"  持久化目录: {CHROMA_DIR}")
    print(f"  collection: {COLLECTION_NAME}")
    print(f"  当前集合内已有向量条数: {len(vectorstore.get()['ids'])}\n")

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
            add_chunks_to_vectorstore(chunks, embeddings)

            total_chunks += len(chunks)
            success_files.append(pdf_file.name)
        except Exception as e:
            print(f"  处理失败: {e}")
            failed_files.append((pdf_file.name, str(e)))
        print()

    # 4) 汇总
    print("===== 汇总 =====")
    print(f"成功: {len(success_files)} 个文件，共写入 {total_chunks} 个 chunk")
    if failed_files:
        print(f"失败: {len(failed_files)} 个文件")
        for name, err in failed_files:
            print(f"  - {name}: {err}")
    print(f"当前集合内向量条数: {len(vectorstore.get()['ids'])}")

    # 5) 抽样验证
    print("\n验证写入结果...")
    verify_vectorstore(vectorstore)
    print("\n完成。")