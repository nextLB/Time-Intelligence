"""Agent 内嵌知识库。对话、管理页和文件同步共享同一份活动版本。"""

import logging
import os
import socket
import subprocess
import threading
import time
from contextlib import contextmanager

import config as cfg

logger = logging.getLogger("agent_engine")
KB = cfg.BASE_DIR / "knowledge_base"


class MilvusServiceManager:
    """在后台加载一次知识库，统一管理同步线程和可选的管理页面。"""

    def __init__(self):
        """只初始化线程状态，选择 Chroma 时不导入知识库和模型。"""
        self.lock = threading.Condition()
        self.stopping = threading.Event()
        self.worker = None
        self.web = None
        self.state = None
        self.readers = 0
        self.retry_at = 0.0

    def ensure_ready(self):
        """尚未就绪时触发后台预热，会话无需等待初始化。"""
        with self.lock:
            if self.stopping.is_set():
                return False
            if self.state is not None:
                return self.state["engine"].ready
        self.start()
        return False

    def start(self):
        """合并并发启动请求，初始化失败后按配置冷却。"""
        with self.lock:
            if self.stopping.is_set() or time.monotonic() < self.retry_at:
                return
            if self.worker and self.worker.is_alive():
                return
            self.worker = threading.Thread(target=self._prepare, name="milvus-runtime", daemon=True)
            self.worker.start()

    @contextmanager
    def get_search_engine(self, mode):
        """每次按活动版本选取引擎，退出时等待已开始的检索完成。"""
        key = {"search": "engine", "business": "business"}.get(mode)
        if key is None:
            raise ValueError(f"不支持的知识库检索模式：{mode}")
        with self.lock:
            if self.stopping.is_set() or self.state is None:
                raise RuntimeError("内嵌知识库尚未就绪")
            engine = self.state[key]
            self.readers += 1
        try:
            yield engine
        finally:
            with self.lock:
                self.readers -= 1
                self.lock.notify_all()

    @staticmethod
    def _listening(port):
        """检查本机端口，避免重复启动服务。"""
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=1):
                return True
        except OSError:
            return False

    def start_milvus(self):
        """从原 Compose 目录启动，先核对数据卷，防止切错 Docker 引擎。"""
        docker = ["wsl.exe", "--", "docker"] if cfg.RAG_MILVUS_USE_WSL else ["docker"]

        def run(args, timeout):
            """限制外部命令等待时间，避免占用 Agent 的控制台输入。"""
            return subprocess.run(args, cwd=KB, stdin=subprocess.DEVNULL,
                                  capture_output=True, timeout=timeout)

        volumes = ["ti-rag-demo_" + name for name in ("metadata", "objects", "index")]
        check = docker + ["volume", "inspect", *volumes]
        if run(check, 15).returncode and os.name == "nt":
            # Docker Desktop 未运行时，WSL 中的 docker 命令也可能暂不可用。
            if run(["docker", "info"], 15).returncode:
                run(["docker", "desktop", "start"], 90).check_returncode()
        if self.stopping.is_set():
            return
        if run(check, 15).returncode:
            raise RuntimeError("未找到 ti-rag-demo 原数据卷，请检查 Docker 和 WSL 集成")
        result = run(docker + ["compose", "-p", "ti-rag-demo", "-f", "compose.yaml",
                               "up", "-d", "--wait", "--wait-timeout", "180"], 190)
        if result.returncode:
            raise RuntimeError(result.stderr.decode(errors="replace")[-600:])

    def _prepare(self):
        """预热成功后才对会话开放检索，管理页故障不影响直接调用。"""
        try:
            if not self._listening(29531):
                if not cfg.RAG_MILVUS_AUTO_START_DOCKER:
                    raise RuntimeError("Milvus 未启动")
                self.start_milvus()
            if self.stopping.is_set():
                return

            # 只在 Milvus 后台预热时加载知识库依赖，避免阻塞 Agent 监听或影响 Chroma。
            from knowledge_base.app.service.main import knowledge_runtime

            with knowledge_runtime(cpu_only=cfg.RAG_MILVUS_USE_CPU) as state:
                with self.lock:
                    if self.stopping.is_set():
                        return
                    self.state = state
                try:
                    logger.info("Milvus 内嵌知识库已就绪，版本 %s，%s",
                                state["version"], state["engine"].health())
                    if cfg.RAG_MILVUS_WEB_ENABLED:
                        self._run_web()
                    self.stopping.wait()
                finally:
                    with self.lock:
                        self.state = None
                        self.lock.wait_for(lambda: self.readers == 0)
        except (Exception, SystemExit):
            with self.lock:
                self.retry_at = time.monotonic() + cfg.RAG_MILVUS_RETRY_SECONDS
            logger.exception("内嵌知识库初始化或运行失败，后续检索将重试")

    def _run_web(self):
        """只托管现有 Web 路由，跳过独立运行时的第二次初始化。"""
        try:
            # 关闭管理页面时无需加载 Uvicorn 和注册 Web 路由。
            from knowledge_base.app.server import create_web_server

            web = create_web_server()
            with self.lock:
                if self.stopping.is_set():
                    return
                self.web = web
            web.run()
        except (Exception, SystemExit):
            logger.exception("知识库管理页面启动失败，Agent 内嵌检索仍可用")
        finally:
            with self.lock:
                self.web = None

    def stop_service(self):
        """先停止接收请求，再等待检索、同步和正在发布的版本收尾。"""
        with self.lock:
            self.stopping.set()
            if self.web is not None:
                self.web.should_exit = True
            worker = self.worker
        if worker:
            worker.join()
            logger.info("Milvus 内嵌知识库已关闭")


service = MilvusServiceManager()
