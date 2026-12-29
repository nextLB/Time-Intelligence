"""RAG 懒加载、启动预热和失败降级封装。

具体实现上变更为不修改 ``RAG.py`` 中已有的 ``ChromaRAG`` 实现，通过继承增加新的
``LazyChromaRAG``：

- 构造对象时不加载模型；
- 首次检索或启动预热时初始化；
- 初始化失败时降级为无知识库模式，并在冷却时间后重试；
- ``start_rag_prewarm()`` 供引擎启动时后台预热。

环境变量：

- ``RAG_PREWARM_ENABLED``：是否启用启动预热，默认 ``true``；
- ``RAG_INIT_RETRY_SECONDS``：初始化失败后的重试间隔，默认 300 秒。
"""

from __future__ import annotations

import logging
import os
import threading
import time

from config import RAG_BACKEND, RAG_ENABLED, RAG_TOP_K
from milvus_service import service
from RAG import ChromaRAG, MilvusRAG

logger = logging.getLogger("agent_engine")


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)

    if raw is None:
        return default

    return raw.strip().lower() in ("1", "true", "yes", "on")


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)

    if raw is None:
        return default

    try:
        return int(raw.strip())
    except (TypeError, ValueError):
        return default


RAG_PREWARM_ENABLED = _env_bool("RAG_PREWARM_ENABLED", True)
RAG_INIT_RETRY_SECONDS = _env_int("RAG_INIT_RETRY_SECONDS", 300)


class LazyChromaRAG(ChromaRAG):
    """ChromaRAG 的懒加载代理。

    复用原类的模型、向量库和检索函数，只把初始化时机推迟到
    ensure_ready() 被调用时。
    """

    _lazy_lock = threading.RLock()
    _lazy_failed_at = 0.0
    _lazy_error = ""

    def __init__(self, enabled: bool = True, top_k: int = 3):
        self.enabled = bool(enabled)
        self.top_k = max(1, int(top_k))
        self._lazy_ready = False

    def ensure_ready(self) -> bool:
        """按需加载模型和向量库；失败时降级并延迟重试。"""
        if not self.enabled:
            return False

        if self._lazy_ready:
            return True

        with LazyChromaRAG._lazy_lock:
            if self._lazy_ready:
                return True

            now = time.monotonic()
            retry_seconds = max(0, int(RAG_INIT_RETRY_SECONDS))

            if (
                LazyChromaRAG._lazy_failed_at > 0
                and now - LazyChromaRAG._lazy_failed_at < retry_seconds
            ):
                return False

            try:
                # 调用原类的初始化逻辑；类级缓存保证进程内只加载一次。
                ChromaRAG.__init__(
                    self,
                    enabled=self.enabled,
                    top_k=self.top_k,
                )
            except Exception as exc:
                LazyChromaRAG._lazy_failed_at = time.monotonic()
                LazyChromaRAG._lazy_error = str(exc)
                logger.exception(
                    "RAG 初始化失败，已降级为无知识库模式；"
                    f"{retry_seconds} 秒后重试"
                )
                return False

            LazyChromaRAG._lazy_failed_at = 0.0
            LazyChromaRAG._lazy_error = ""
            self._lazy_ready = True
            return True

    def rag_search(
        self,
        query: str,
        k: int | None = None,
        search_type: str = "similarity",
    ):
        """检索前先保证 RAG 已懒加载；不可用时返回空结果。"""
        if not self.enabled:
            return []

        if not isinstance(query, str) or not query.strip():
            return []

        if not self.ensure_ready():
            return []

        return super().rag_search(query, k, search_type)

    def _build_rag_context(self, query: str) -> str:
        """构建参考资料；RAG 不可用时返回空串，不影响对话。"""
        if not self.enabled:
            return ""

        if not self.ensure_ready():
            return ""

        return super()._build_rag_context(query)


class LazyMilvusRAG(MilvusRAG):
    """内嵌知识库只在首次预热或检索时加载，所有会话共用。"""

    def rag_search(self, query, k=None):
        """未就绪时让会话层报告失败，后续请求可自动重试。"""
        if not self.enabled or not isinstance(query, str) or not query.strip():
            return []
        if not service.ensure_ready():
            raise RuntimeError("知识库尚未就绪，本轮跳过检索")
        return super().rag_search(query, k)


def start_milvus_prewarm():
    """在后台加载 Milvus 索引、模型和可选管理页面。"""
    service.start()


def stop_rag() -> None:
    """引擎退出时等待内嵌知识库安全释放文件、线程及数据库连接。"""
    if RAG_BACKEND == "milvus":
        service.stop_service()


def prewarm_rag(
    enabled: bool | None = None,
    top_k: int | None = None,
) -> bool:
    """初始化 RAG 供后台预热使用；不抛异常。"""
    if enabled is None:
        enabled = RAG_ENABLED

    if top_k is None:
        top_k = RAG_TOP_K

    try:
        if RAG_BACKEND == "milvus":
            return bool(enabled and service.ensure_ready())
        rag = LazyChromaRAG(enabled=enabled, top_k=top_k)
        return rag.ensure_ready()
    except Exception:
        logger.exception("RAG 预热异常，已降级为无知识库模式")
        return False


def start_rag_prewarm() -> None:
    """引擎启动时调用：后台线程预热 RAG，不阻塞连接。"""
    if not RAG_ENABLED or not RAG_PREWARM_ENABLED:
        return

    if RAG_BACKEND == "milvus":
        start_milvus_prewarm()
        return

    def run() -> None:
        started = time.monotonic()
        logger.info("RAG 后台预热开始")
        ok = prewarm_rag()
        elapsed = time.monotonic() - started

        if ok:
            logger.info(f"RAG 预热完成，耗时 {elapsed:.1f}s")
        else:
            logger.warning(
                "RAG 预热未完成，当前降级为无知识库模式，"
                f"耗时 {elapsed:.1f}s"
            )

    threading.Thread(
        target=run,
        name="rag-prewarm",
        daemon=True,
    ).start()
