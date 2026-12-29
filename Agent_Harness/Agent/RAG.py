"""RAG 封装：嵌入模型、Chroma 向量库与相似度检索。"""

import logging
import os
import threading

import config as cfg
from milvus_service import service

# 必须在导入 LangChain 模型组件前设置离线模式，避免组件读取默认联网配置。
os.environ["HF_HUB_OFFLINE"] = "1"
os.environ["TRANSFORMERS_OFFLINE"] = "1"

from langchain_chroma import Chroma
from langchain_huggingface import HuggingFaceEmbeddings

from config import (
    RAG_CHROMA_DIR,
    RAG_COLLECTION_NAME,
    RAG_EMBED_MODEL_NAME,
    RAG_MODEL_CACHE_DIR,
)


logger = logging.getLogger("agent_engine")


class ChromaRAG:
    """Chroma + HuggingFaceEmbeddings 的 RAG 封装。

    类级缓存保证整个进程只加载一次嵌入模型、只连接一次向量库。
    """

    _embeddings = None
    _vectorstore = None
    _rag_lock = threading.Lock()

    def __init__(self, enabled: bool = True, top_k: int = 3):
        self.enabled = enabled
        self.top_k = max(1, int(top_k))

        self.embeddings = self.init_embeddings()
        self.vectorstore = self.init_vectorstore(self.embeddings)

    def init_embeddings(self):
        """初始化嵌入模型（进程内单例）。"""
        if ChromaRAG._embeddings is not None:
            return ChromaRAG._embeddings

        with ChromaRAG._rag_lock:
            if ChromaRAG._embeddings is not None:
                return ChromaRAG._embeddings

            RAG_MODEL_CACHE_DIR.mkdir(parents=True, exist_ok=True)

            ChromaRAG._embeddings = HuggingFaceEmbeddings(
                model_name=RAG_EMBED_MODEL_NAME,
                cache_folder=str(RAG_MODEL_CACHE_DIR),
                encode_kwargs={"normalize_embeddings": True},
            )

            logger.info(
                f"RAG 嵌入模型已加载：{RAG_EMBED_MODEL_NAME}"
            )

            return ChromaRAG._embeddings

    def init_vectorstore(self, embeddings):
        """连接/创建 Chroma 持久化向量库（进程内单例）。"""
        if ChromaRAG._vectorstore is not None:
            return ChromaRAG._vectorstore

        with ChromaRAG._rag_lock:
            if ChromaRAG._vectorstore is not None:
                return ChromaRAG._vectorstore

            RAG_CHROMA_DIR.mkdir(parents=True, exist_ok=True)

            ChromaRAG._vectorstore = Chroma(
                collection_name=RAG_COLLECTION_NAME,
                embedding_function=embeddings,
                persist_directory=str(RAG_CHROMA_DIR),
            )

            logger.info(
                f"RAG 向量库已连接：{RAG_CHROMA_DIR} "
                f"collection={RAG_COLLECTION_NAME}"
            )

            return ChromaRAG._vectorstore

    def rag_search(
        self,
        query: str,
        k: int | None = None,
        search_type: str = "similarity",
    ):
        """向量库检索，返回 [(doc, score), ...]。"""
        if not isinstance(query, str) or not query.strip():
            return []

        query = query.strip()

        if k is None:
            k = self.top_k
        k = max(1, int(k))

        if search_type == "similarity":
            results = self.vectorstore.similarity_search_with_score(
                query,
                k=k,
            )

        else:
            raise ValueError(f"不支持的检索方式: {search_type}")

        logger.info(
            f"RAG 检索 query={query!r} "
            f"search_type={search_type} k={k} "
            f"命中={len(results)}"
        )

        return results

    def _build_rag_context(self, query: str) -> str:
        """按开关检索并拼装参考资料；无结果或失败返回空串。"""
        if not self.enabled:
            return ""

        try:
            results = self.rag_search(query)
        except Exception:
            logger.exception("RAG 检索失败，本轮跳过")
            return ""

        if not results:
            return ""

        parts: list[str] = []

        for index, (doc, score) in enumerate(results, start=1):
            meta = doc.metadata or {}
            chunk_id = meta.get("chunk_id", "unknown")
            page = meta.get("page", "na")
            content = (doc.page_content or "").strip()

            parts.append(
                f"[{index}] (chunk_id={chunk_id}, page={page}, "
                f"score={score:.4f})\n{content}"
            )

        logger.info(f"RAG 命中 {len(parts)} 条参考资料")

        return "\n\n".join(parts)


class MilvusRAG:
    """直接使用 Agent 内嵌知识库的活动版本、混合检索和精排结果。"""

    def __init__(self, enabled=True, top_k=6):
        """只保存参数，不加载本地模型。"""
        self.enabled = enabled
        self.top_k = top_k

    def rag_search(self, query, k=None):
        """与管理页沿用相同的查询长度和返回条数限制。"""
        if not self.enabled or not isinstance(query, str) or not query.strip():
            return []
        mode = cfg.RAG_MILVUS_SEARCH_MODE
        top_k = max(1, min(10, int(self.top_k if k is None else k)))
        with service.get_search_engine(mode) as engine:
            result = engine.search(query.strip()[:2048], top_k, None, cfg.RAG_MILVUS_USE_CACHE)
        hits = result["hits"]
        logger.info("Milvus 内嵌检索 mode=%s 命中=%d 耗时=%sms",
                    mode, len(hits), result.get("timings_ms", {}).get("total"))
        return hits

    def _build_rag_context(self, query):
        """只注入正文及引用，优先采用文档印刷页码，避免暴露本地路径。"""
        parts = []
        for hit in self.rag_search(query):
            text = hit["text"].strip()
            if not text:
                continue
            ref = hit.get("citation") or {}
            title = ref.get("title") or hit.get("title") or hit.get("doc_id", "")
            page = ref.get("page_label") or ref.get("location") or "未知"
            parts.append(
                f"[{len(parts)+1}] {title} | 章节：{ref.get('section') or '未标注'}"
                f" | 页码：{page} | chunk_id={hit['chunk_id']}\n{text}"
            )
        return "\n\n".join(parts)

