"""用户会话：保存对话上下文、调用大模型与 RAG 向量库。"""

import json
import logging
import socket
import threading
from datetime import datetime

from langchain_core.messages import (
    AIMessage,
    BaseMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)
from langchain_openai import ChatOpenAI

from config import (
    BASE_URL,
    HISTORY_ENABLED,
    HISTORY_ROOT_DIR,
    MAX_TOOL_ROUNDS,
    RAG_ENABLED,
    RAG_TOP_K,
    SYSTEM_PROMPT,
    TEMPERATURE,
    TOOL_CALLING_ENABLED,
)

from account_store import make_history_key
from conversation_store import ConversationStore
from RAG import ChromaRAG
from tools import get_default_registry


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
        account: dict,
    ):
        if not account or "account_id" not in account:
            raise ValueError("账号信息缺失")

        self.user_id = user_id
        self.sk_key = sk_key
        self.conn = conn
        self.model = model

        self.account = dict(account)
        self.account_id = int(account["account_id"])
        self.history_key = (
            str(account.get("history_key") or "")
            or make_history_key(
                self.account_id,
                str(account.get("username") or "user"),
            )
        )
        self.alive = True
        self.lock = threading.Lock()
        self.messages: list[BaseMessage] = []
        self.llm = ChatOpenAI(
            model=model,
            api_key=sk_key,
            base_url=BASE_URL,
            temperature=TEMPERATURE,
            stream_usage=True,
        )

        # RAG：创建独立封装对象（内部类级单例，进程内只加载一次）
        self.rag = ChromaRAG(enabled=RAG_ENABLED, top_k=RAG_TOP_K)

        # 工具：进程级单例注册表 + 绑定到模型（只绑定一次）
        self.tools = get_default_registry()

        tool_list = (
            self.tools.list_tools()
            if TOOL_CALLING_ENABLED
            else []
        )

        self.llm_with_tools = (
            self.llm.bind_tools(tool_list)
            if tool_list
            else self.llm
        )

        # 历史会话：每个账号一个磁盘目录，只保留当前会话在内存
        self.history_store = (
            ConversationStore(HISTORY_ROOT_DIR, self.history_key)
            if HISTORY_ENABLED
            else None
        )
        self.conversation_id = ""
        self.conversation_title = "新对话"
        self.conversation_created_at = ""
        self.conversation_updated_at = ""
        self.history_dirty = False

        self._start_new_conversation()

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

    # --------------------------------------------------------
    # 历史会话
    # --------------------------------------------------------

    def _build_system_message(self) -> SystemMessage:
        """按当前模型重新生成系统提示词。"""
        return SystemMessage(
            content=(
                f"{SYSTEM_PROMPT}\n\n"
                f"你当前由 {self.model} 模型驱动，"
                f"被问及模型身份时请如实回答。"
            )
        )

    def _display_records(self) -> list[dict]:
        """把内存消息转成可持久化、可下发的简单记录。"""
        records: list[dict] = []

        for message in self.messages:
            if isinstance(message, HumanMessage):
                records.append({
                    "role": "user",
                    "content": message.content,
                })
            elif isinstance(message, AIMessage):
                records.append({
                    "role": "assistant",
                    "content": message.content,
                })

        return records

    def _apply_records(self, records: list[dict]) -> None:
        """用磁盘记录重建内存上下文，SystemMessage 重新生成。"""
        messages: list[BaseMessage] = [self._build_system_message()]

        for record in records:
            role = record.get("role")
            content = record.get("content", "")

            if role == "user":
                messages.append(HumanMessage(content=content))
            elif role == "assistant":
                messages.append(AIMessage(content=content))
            else:
                logger.warning(
                    f"user_id={self.user_id} "
                    f"忽略未知历史角色：{role}"
                )

        self.messages = messages

    @staticmethod
    def _make_title(records: list[dict]) -> str:
        """用第一条用户消息生成会话标题。"""
        for record in records:
            if record.get("role") != "user":
                continue

            text = " ".join(
                str(record.get("content") or "").split()
            )

            if not text:
                continue

            if len(text) > 24:
                return text[:24] + "…"

            return text

        return "新对话"

    def _start_new_conversation(self) -> None:
        """重置为新的空会话（不保存旧会话）。"""
        self.messages = [self._build_system_message()]
        self.history_dirty = False

        if self.history_store is None:
            self.conversation_id = ""
            self.conversation_title = "新对话"
            self.conversation_created_at = ""
            self.conversation_updated_at = ""
            return

        self.history_store.ensure_user_dir()

        now = datetime.now().isoformat(timespec="seconds")

        self.conversation_id = self.history_store.new_conversation_id()
        self.conversation_title = "新对话"
        self.conversation_created_at = now
        self.conversation_updated_at = now

    def conversation_summary(self) -> dict:
        """返回当前会话的摘要，供协议事件使用。"""
        return {
            "conversation_id": self.conversation_id,
            "title": self.conversation_title,
            "created_at": self.conversation_created_at,
            "updated_at": self.conversation_updated_at,
            "message_count": len(self._display_records()),
        }

    def list_history(self) -> list[dict]:
        """列出当前用户的历史会话摘要。"""
        if self.history_store is None:
            return []

        return self.history_store.list_conversations()

    def new_conversation(self) -> dict:
        """保存当前会话后，切换到新的空会话。"""
        if not self.save_current_conversation(strict=True):
            raise RuntimeError("当前会话保存失败，无法新建对话")

        self._start_new_conversation()

        return {
            "conversation_id": self.conversation_id,
            "title": self.conversation_title,
            "created_at": self.conversation_created_at,
            "updated_at": self.conversation_updated_at,
            "messages": [],
        }

    def load_conversation(self, conversation_id: str) -> dict:
        """读取目标会话，保存当前会话后切换过去。"""
        if self.history_store is None:
            raise RuntimeError("历史会话功能未启用")

        # 先读目标文件，读取失败时保持当前会话不变
        data = self.history_store.load_conversation(conversation_id)
        records = data.get("messages") or []

        if not self.save_current_conversation(strict=True):
            raise RuntimeError("当前会话保存失败，无法切换对话")

        self._apply_records(records)

        self.conversation_id = (
            data.get("conversation_id") or conversation_id
        )
        self.conversation_title = data.get("title") or "新对话"
        self.conversation_created_at = (
            data.get("created_at")
            or datetime.now().isoformat(timespec="seconds")
        )
        self.conversation_updated_at = data.get("updated_at") or ""
        self.history_dirty = False

        return {
            "conversation_id": self.conversation_id,
            "title": self.conversation_title,
            "created_at": self.conversation_created_at,
            "updated_at": self.conversation_updated_at,
            "messages": records,
        }

    def save_current_conversation(
        self,
        strict: bool = False,
        force: bool = False,
    ) -> bool:
        """保存当前会话；strict=True 时失败抛出异常。"""
        if self.history_store is None or not self.conversation_id:
            return True

        if not self.history_dirty and not force:
            return True

        records = self._display_records()

        # 只有 SystemMessage 的空会话不落盘
        if not records:
            self.history_dirty = False
            return True

        if self.conversation_title == "新对话":
            self.conversation_title = self._make_title(records)

        try:
            summary = self.history_store.save_conversation(
                conversation_id=self.conversation_id,
                title=self.conversation_title,
                created_at=self.conversation_created_at,
                model=self.model,
                messages=records,
            )
        except Exception:
            logger.exception(
                f"user_id={self.user_id} 保存会话失败："
                f"{self.conversation_id}"
            )

            if strict:
                raise

            return False

        self.conversation_updated_at = summary.get(
            "updated_at",
            "",
        )
        self.history_dirty = False

        logger.info(
            f"user_id={self.user_id} 会话已保存："
            f"{self.conversation_id} messages={len(records)}"
        )

        return True

    # --------------------------------------------------------
    # 推理
    # --------------------------------------------------------

    def _accumulate_usage(
        self,
        chunk,
        total_usage: dict,
    ) -> None:
        """累加单个流式片段携带的 token 用量。"""
        usage = getattr(chunk, "usage_metadata", None)

        if usage:
            total_usage["prompt_tokens"] += (
                usage.get("input_tokens") or 0
            )
            total_usage["completion_tokens"] += (
                usage.get("output_tokens") or 0
            )
            total_usage["total_tokens"] += (
                usage.get("total_tokens") or 0
            )

    def _finalize_answer(
        self,
        turn_parts: list[str],
        total_usage: dict,
        served_model,
    ) -> None:
        """无工具调用：写入最终回答、记录日志并推送 response_done。"""
        answer_text = "".join(turn_parts)

        self.messages.append(
            AIMessage(content=answer_text)
        )

        saved = False

        if self.history_store is not None:
            self.history_dirty = True
            saved = self.save_current_conversation()

        logger.info(
            f"user_id={self.user_id} "
            f"请求model={self.model} "
            f"接口={BASE_URL} "
            f"API返回model={served_model} "
            f"回答字符数={len(answer_text)} "
            f"usage={total_usage}"
        )

        self.send({
            "type": "response_done",
            "text": answer_text,
            "usage": total_usage,
        })

        if saved:
            self.send({
                "type": "history_saved",
                "conversation": self.conversation_summary(),
            })
        elif self.history_store is not None:
            self.send({
                "type": "history_error",
                "message": "本轮回答已生成，但历史会话保存失败",
            })

    def _execute_tool_calls(
        self,
        llm_messages: list[BaseMessage],
        gathered: BaseMessage,
        tool_calls: list[dict],
    ) -> None:
        """有工具调用：把助手请求与工具执行结果回填到本轮上下文。"""
        llm_messages.append(
            AIMessage(
                content=gathered.content or "",
                tool_calls=tool_calls,
            )
        )

        # 依次执行工具，并把结果作为 ToolMessage 回填
        for call in tool_calls:
            name = call.get("name")
            args = call.get("args") or {}
            call_id = call.get("id")

            try:
                result = self.tools.invoke(name, args)
                result_text = str(result)
            except Exception as exc:
                logger.exception(
                    f"user_id={self.user_id} "
                    f"工具执行失败：{name}"
                )
                result_text = f"工具执行失败：{exc}"

            logger.info(
                f"user_id={self.user_id} 工具调用 "
                f"name={name} args={args} "
                f"result={result_text!r}"
            )

            llm_messages.append(
                ToolMessage(
                    content=result_text,
                    tool_call_id=call_id,
                )
            )

    def handle_chat(self, text: str) -> None:
        """执行一轮推理：支持按需调用工具，流式推送最终回答。"""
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

        total_usage = {
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "total_tokens": 0,
        }
        served_model = None

        try:
            # 最多 MAX_TOOL_ROUNDS 次工具调用 + 1 次最终回答
            for _round in range(MAX_TOOL_ROUNDS + 1):
                gathered = None
                turn_parts: list[str] = []

                # 流式消费一次模型输出
                for chunk in self.llm_with_tools.stream(llm_messages):
                    if not self.alive:
                        return

                    # 累加 token 用量
                    self._accumulate_usage(chunk, total_usage)

                    # 记录接口实际返回的模型标识
                    metadata = getattr(
                        chunk,
                        "response_metadata",
                        None,
                    )

                    if metadata:
                        model_name = (
                            metadata.get("model_name")
                            or metadata.get("model")
                        )

                        if model_name:
                            served_model = model_name

                    # 合并片段，用于拿到完整的 tool_calls
                    gathered = (
                        chunk
                        if gathered is None
                        else gathered + chunk
                    )

                    # 实时推送文本增量
                    content = chunk.content

                    if isinstance(content, str) and content:
                        turn_parts.append(content)

                        if not self._send_delta(content):
                            return

                if not self.alive:
                    return

                if gathered is None:
                    break

                tool_calls = (
                    getattr(gathered, "tool_calls", None) or []
                )

                # 情况 A：无工具调用 → 这就是最终回答
                if not tool_calls:
                    self._finalize_answer(
                        turn_parts,
                        total_usage,
                        served_model,
                    )
                    return

                # 情况 B：有工具调用 → 追加请求并执行工具
                self._execute_tool_calls(
                    llm_messages,
                    gathered,
                    tool_calls,
                )

            # 超过最大轮数仍无最终回答 → 终止本轮
            logger.warning(
                f"user_id={self.user_id} 工具调用轮数超限"
            )

            del self.messages[history_index:]

            self.send({
                "type": "error",
                "message": "工具调用轮数超限，已终止本轮",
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
