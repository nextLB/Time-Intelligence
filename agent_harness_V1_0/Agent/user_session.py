"""用户会话：保存对话上下文、调用大模型与 RAG 向量库。"""

import json
import logging
import socket
import threading

from langchain_core.messages import (
    AIMessage,
    BaseMessage,
    HumanMessage,
    SystemMessage,
)
from langchain_openai import ChatOpenAI

from config import (
    BASE_URL,
    RAG_ENABLED,
    RAG_TOP_K,
    SYSTEM_PROMPT,
    TEMPERATURE,
)

from RAG import ChromaRAG


logger = logging.getLogger("agent_engine")


def _send_event(conn: socket.socket, event: dict) -> None:
    """发送一条 ASCII-only JSONL 事件。"""
    payload = json.dumps(
        event,
        ensure_ascii=True,
        separators=(",", ":"),
    )
    conn.sendall(payload.encode("ascii") + b"\n")


class UserSession:
    """一条 TCP 连接对应的用户会话。

    user_id 既是协议中的用户标识，也可以看作该会话的线程 id：
    对话上下文保存在本对象内，连接断开后连同 ID 一起销毁回收。
    """

    def __init__(
        self,
        user_id: int,
        sk_key: str,
        conn: socket.socket,
        model: str,
    ):
        self.user_id = user_id
        self.sk_key = sk_key
        self.conn = conn
        self.model = model
        self.alive = True
        self.lock = threading.Lock()
        self.messages: list[BaseMessage] = [
            SystemMessage(
                content=(
                    f"{SYSTEM_PROMPT}\n\n"
                    f"你当前由 {model} 模型驱动，"
                    f"被问及模型身份时请如实回答。"
                )
            ),
        ]
        self.llm = ChatOpenAI(
            model=model,
            api_key=sk_key,
            base_url=BASE_URL,
            temperature=TEMPERATURE,
            stream_usage=True,
        )

        # RAG：创建独立封装对象（内部类级单例，进程内只加载一次）
        self.rag = ChromaRAG(enabled=RAG_ENABLED, top_k=RAG_TOP_K)

    def is_alive(self) -> bool:
        return self.alive

    def send(self, event: dict) -> bool:
        """向客户端发送事件，自动附加 user_id。"""
        if not self.alive:
            return False

        payload = dict(event)
        payload["user_id"] = self.user_id

        with self.lock:
            try:
                _send_event(self.conn, payload)
                return True
            except Exception:
                self.alive = False
                return False

    def _send_delta(self, text: str) -> bool:
        return self.send({
            "type": "response_delta",
            "text": text,
        })

    def handle_chat(self, text: str) -> None:
        """执行一轮 LangChain 流式推理，边生成边推送给客户端。"""
        if not self.alive:
            return

        # RAG 知识库检索
        rag_context = self.rag._build_rag_context(text)

        # 记录本轮用户消息的位置；失败时从这里截断，保持上下文干净
        history_index = len(self.messages)
        self.messages.append(HumanMessage(content=text))

        if not self.send({"type": "response_started"}):
            del self.messages[history_index:]
            return

        # 构造本轮实际送给模型的上下文：
        # 参考资料作为临时 SystemMessage 插在当前问题之前，
        # 只用于本次推理，不写入永久历史
        llm_messages = list(self.messages)
        if rag_context:
            llm_messages.insert(
                len(llm_messages) - 1,
                SystemMessage(
                    content=(
                        "以下是与用户问题相关的参考资料，"
                        "请结合资料回答；若资料与问题无关可忽略：\n\n"
                        f"{rag_context}"
                    )
                ),
            )

        answer_parts: list[str] = []
        usage_data = None
        served_model = None

        try:
            for chunk in self.llm.stream(llm_messages):
                if not self.alive:
                    return

                usage = getattr(chunk, "usage_metadata", None)

                if usage:
                    usage_data = {
                        "prompt_tokens": usage.get("input_tokens"),
                        "completion_tokens": usage.get("output_tokens"),
                        "total_tokens": usage.get("total_tokens"),
                    }

                # 记录接口实际返回的模型标识，用于核对请求是否被转发
                metadata = getattr(chunk, "response_metadata", None)

                if metadata:
                    model_name = (
                        metadata.get("model_name")
                        or metadata.get("model")
                    )

                    if model_name:
                        served_model = model_name

                content = chunk.content

                if isinstance(content, str) and content:
                    answer_parts.append(content)

                    if not self._send_delta(content):
                        return

            if not self.alive:
                return

            answer_text = "".join(answer_parts)

            self.messages.append(AIMessage(content=answer_text))

            logger.info(
                f"user_id={self.user_id} 请求model={self.model} "
                f"接口={BASE_URL} API返回model={served_model} "
                f"回答字符数={len(answer_text)} usage={usage_data}"
            )

            self.send({
                "type": "response_done",
                "text": answer_text,
                "usage": usage_data,
            })

        except Exception as exc:
            logger.exception(
                f"user_id={self.user_id} 模型请求失败"
            )

            del self.messages[history_index:]

            self.send({
                "type": "error",
                "message": str(exc),
            })

    def close(self) -> None:
        self.alive = False
        self.messages.clear()
