"""用户会话：保存对话上下文、调用大模型与 RAG 向量库。"""

import base64
import json
import logging
import threading
import time
import uuid
from datetime import datetime
from typing import Annotated, Callable, TypedDict

from langchain_core.messages import (
    AIMessage,
    BaseMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)
from langchain_openai import ChatOpenAI
from langgraph.graph import END, StateGraph
from langgraph.graph.message import add_messages

from config import (
    BASE_URL,
    CLIENT_CONFIRM_TIMEOUT,
    CLIENT_TOOL_MAX_OUTPUT_CHARS,
    CLIENT_TOOL_TIMEOUT,
    HISTORY_ENABLED,
    HISTORY_ROOT_DIR,
    MAX_TOOL_ROUNDS,
    RAG_BACKEND,
    MULTIMODAL_BATCH_MAX_BYTES,
    RAG_ENABLED,
    RAG_TOP_K,
    SYSTEM_PROMPT,
    TEMPERATURE,
    TOOL_CALLING_ENABLED,
)

from account_store import make_history_key
from conversation_store import ConversationStore
from file_receive import FileReceiveManager, save_image_attachment
from rag_lazy import LazyChromaRAG, LazyMilvusRAG
from tool_runtime import (
    current_session,
    current_tool_call_id,
    result_indicates_failure,
    should_display_tool,
    summarize_tool_args,
    summarize_tool_result,
    tool_display_name,
)
from tools import get_default_registry


logger = logging.getLogger("agent_engine")

# 这些钉钉工具的参数带有“以谁的身份执行/查询谁的数据”的含义。
# 参数留空时使用 OAuth 绑定身份；显式传入时也必须等于当前绑定身份，
# 避免历史监控目标或旧配置 ID 被再次当作当前身份使用。
_DINGTALK_BOUND_IDENTITY_ARGS = {
    "dingtalk_submit_test_form_one": "originator_user_id",
    "dingtalk_list_pending_approvals": "user_id",
    "dingtalk_execute_approval_task": "actioner_user_id",
    "dingtalk_submit_general_form": "originator_user_id",
    "dingtalk_list_user_visible_approval_templates": "user_id",
    "dingtalk_find_approval_form_by_name": "user_id",
    "dingtalk_stop_approval_monitor": "user_id",
    "dingtalk_start_approval_monitor": "user_id",
    "dingtalk_list_approval_events": "user_id",
}


class AgentState(TypedDict):
    """LangGraph 单 Agent ReAct 状态。"""

    messages: Annotated[list[BaseMessage], add_messages]
    tool_rounds: int
    error: str | None


class UserSession:
    """一条 TCP 连接对应的用户会话。

    user_id 既是协议中的用户标识，也可以看作该会话的线程 id：
    对话上下文保存在本对象内，连接断开后连同 ID 一起销毁回收。
    """

    def __init__(
        self,
        user_id: int,
        sk_key: str,
        sender: Callable[[dict], bool],
        model: str,
        account: dict,
        dingtalk_identity_saver: (
            Callable[[int, str, int], None] | None
        ) = None,
    ):
        if not account or "account_id" not in account:
            raise ValueError("账号信息缺失")

        self.user_id = user_id
        self.sk_key = sk_key
        self.sender = sender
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

        # 钉钉身份只认通过“钉钉登录”验证后的绑定，不再使用手动值或默认值。
        self.dingtalk_user_id = ""
        try:
            # 仅在需要钉钉身份时加载认证模块，避免将它变成 Agent 启动依赖。
            from ding_talk_class.dingtalk_oauth import get_bound_identity

            binding = get_bound_identity(self.account_id)
            if binding is not None:
                self.dingtalk_user_id = str(
                    binding.get("dingtalk_user_id") or ""
                ).strip()
        except Exception:
            logger.exception("读取钉钉登录绑定失败")

        try:
            self.dingtalk_dept_id = int(
                account.get("dingtalk_dept_id") or 0
            )
        except (TypeError, ValueError):
            self.dingtalk_dept_id = 0

        if self.dingtalk_dept_id < 0:
            self.dingtalk_dept_id = 0

        self._dingtalk_identity_saver = dingtalk_identity_saver
        self.alive = True
        self.messages: list[BaseMessage] = []
        self.llm = ChatOpenAI(
            model=model,
            api_key=sk_key,
            base_url=BASE_URL,
            temperature=TEMPERATURE,
            stream_usage=True,
        )

        # RAG：创建独立封装对象（内部类级单例，进程内只加载一次）
        self.rag = LazyChromaRAG(enabled=RAG_ENABLED, top_k=RAG_TOP_K)
        self.milvus_rag = LazyMilvusRAG(enabled=RAG_ENABLED, top_k=RAG_TOP_K)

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

        # LangGraph：编译一次，后续每轮对话复用
        self.app = self._build_agent_graph()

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

        # 客户端工具调用（由 Harness App 执行）
        self.pending_client_tools: dict[str, dict] = {}
        self.pending_client_tools_lock = threading.Lock()

        # 引擎侧工具执行前，请求客户端弹窗确认
        self.pending_confirmations: dict[str, dict] = {}
        self.pending_confirmations_lock = threading.Lock()

        # 刚上传完成、尚未提醒模型读取的会话文件；
        # 只在下一轮推理中以临时 SystemMessage 注入，不写入永久历史。
        self.pending_uploaded_files: list[dict] = []
        self.pending_uploaded_files_lock = threading.Lock()

        # 单会话推理并发保护
        self.infer_lock = threading.Lock()

        self._start_new_conversation()

        # 文件接收：只负责落盘，不参与模型推理
        self.receive_manager = FileReceiveManager(self)

    def is_alive(self) -> bool:
        return self.alive

    def send(self, event: dict) -> bool:
        """向客户端发送事件；编码、加锁、附加 user_id 由 sender 负责。"""
        if not self.alive:
            return False

        if not self.sender(event):
            self.alive = False
            return False

        return True

    def _send_delta(self, text: str) -> bool:
        return self.send({
            "type": "response_delta",
            "text": text,
        })

    # --------------------------------------------------------
    # 引擎执行状态与工具进度
    # --------------------------------------------------------

    def send_engine_status(self, phase: str, text: str) -> None:
        self.send({
            "type": "engine_status",
            "phase": phase,
            "text": text,
        })

    def send_engine_tool_started(
        self,
        call_id: str,
        name: str,
        summary: str,
    ) -> None:
        self.send({
            "type": "engine_tool_started",
            "call_id": call_id,
            "name": name,
            "display_name": tool_display_name(name),
            "summary": summary,
        })

    def send_engine_tool_progress(
        self,
        call_id: str,
        text: str,
        is_stderr: bool = False,
    ) -> None:
        if not text:
            return

        self.send({
            "type": "engine_tool_progress",
            "call_id": call_id,
            "text": text,
            "is_stderr": bool(is_stderr),
        })

    def send_engine_tool_finished(
        self,
        call_id: str,
        ok: bool,
        duration_ms: int,
        summary: str,
        error: str = "",
    ) -> None:
        self.send({
            "type": "engine_tool_finished",
            "call_id": call_id,
            "ok": bool(ok),
            "duration_ms": int(duration_ms),
            "summary": summary,
            "error": error,
        })

    def _get_active_rag(self):
        """保留两套懒加载实例，只调用配置选中的后端。"""
        return self.milvus_rag if RAG_BACKEND == "milvus" else self.rag

    def _build_rag_context_with_activity(self, query: str) -> str:
        """执行 RAG 检索，并向客户端显示检索卡片和进度。"""
        rag = self._get_active_rag()
        if not rag.enabled:
            return ""

        call_id = str(uuid.uuid4())
        start = time.monotonic()

        self.send_engine_tool_started(
            call_id,
            "rag_search",
            summarize_tool_args(
                "rag_search",
                {"query": query},
            ),
        )
        self.send_engine_tool_progress(
            call_id,
            "正在检索知识库…",
        )

        ok = True
        error = ""
        context = ""

        try:
            context = rag._build_rag_context(query)
        except Exception as exc:
            ok = False
            error = str(exc)
            logger.exception(
                f"user_id={self.user_id} RAG 检索失败"
            )

        duration_ms = int(
            (time.monotonic() - start) * 1000
        )

        if not ok:
            summary = "知识库检索失败"
        elif context:
            summary = f"已注入 {len(context)} 字符参考资料"
        else:
            summary = "未命中参考资料"

        self.send_engine_tool_finished(
            call_id,
            ok,
            duration_ms,
            summary,
            error,
        )

        return context

    # --------------------------------------------------------
    # 钉钉默认身份
    # --------------------------------------------------------

    def resolve_dingtalk_user_id(self, explicit: str = "") -> str:
        """解析 userId；只能使用显式参数或 OAuth 验证后的绑定身份。"""
        explicit = str(explicit or "").strip()

        if explicit:
            return explicit

        try:
            # 仅在需要钉钉身份时加载认证模块，避免将它变成 Agent 启动依赖。
            from ding_talk_class.dingtalk_oauth import get_bound_identity

            binding = get_bound_identity(self.account_id)
            if binding is not None:
                return str(binding.get("dingtalk_user_id") or "").strip()
        except Exception:
            logger.exception("读取钉钉登录绑定失败")

        return ""

    def resolve_dingtalk_dept_id(self, explicit: int = 0) -> int:
        """按“显式参数 > 账号保存值”解析部门 ID，不再提供默认值。"""
        try:
            explicit = int(explicit or 0)
        except (TypeError, ValueError):
            explicit = 0

        if explicit > 0:
            return explicit

        if self.dingtalk_dept_id > 0:
            return self.dingtalk_dept_id

        return 0

    def set_dingtalk_identity(
        self,
        user_id: str = "",
        dept_id: int = 0,
        clear: bool = False,
    ) -> dict:
        """更新当前账号默认使用的钉钉身份并持久化。"""
        user_id = str(user_id or "").strip()

        try:
            dept_id = int(dept_id or 0)
        except (TypeError, ValueError):
            raise ValueError("部门 ID 必须是整数")

        if dept_id < 0:
            raise ValueError("部门 ID 必须是非负整数")

        if clear:
            self.dingtalk_user_id = ""
            self.dingtalk_dept_id = 0
        else:
            if not user_id and dept_id <= 0:
                raise ValueError("请至少提供 userId 或部门 ID")

            if user_id:
                self.dingtalk_user_id = user_id

            if dept_id > 0:
                self.dingtalk_dept_id = dept_id

        self.account["dingtalk_user_id"] = self.dingtalk_user_id
        self.account["dingtalk_dept_id"] = self.dingtalk_dept_id

        persisted = True

        if self._dingtalk_identity_saver is not None:
            try:
                self._dingtalk_identity_saver(
                    self.account_id,
                    self.dingtalk_user_id,
                    self.dingtalk_dept_id,
                )
            except Exception:
                persisted = False
                logger.exception(
                    f"user_id={self.user_id} 保存钉钉身份失败"
                )

        result = {
            "dingtalk_user_id": self.dingtalk_user_id,
            "dingtalk_dept_id": self.dingtalk_dept_id,
            "persisted": persisted,
        }

        self.send({
            "type": "dingtalk_identity_updated",
            "dingtalk_user_id": self.dingtalk_user_id,
            "dingtalk_dept_id": self.dingtalk_dept_id,
        })

        return result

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

    @staticmethod
    def _usage_from_message(message: AIMessage) -> dict | None:
        """从助手消息中取出本轮 token 用量，有效时才返回。"""
        usage = getattr(message, "additional_kwargs", {}).get("usage")

        if not isinstance(usage, dict):
            return None

        try:
            prompt_tokens = int(usage.get("prompt_tokens") or 0)
            completion_tokens = int(
                usage.get("completion_tokens") or 0
            )
            total_tokens = int(usage.get("total_tokens") or 0)
        except (TypeError, ValueError):
            return None

        if (
            prompt_tokens <= 0
            and completion_tokens <= 0
            and total_tokens <= 0
        ):
            return None

        return {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": total_tokens,
        }

    @staticmethod
    def _build_multimodal_message(
        text: str,
        images: list[dict] | None,
    ) -> HumanMessage:
        """构造 OpenAI 兼容的文本 + 图片内容块。"""
        content: list[dict] = [
            {
                "type": "text",
                "text": text.strip() or "请描述这张图片。",
            }
        ]

        for image in images or []:
            data = image.get("data") or ""
            mime = image.get("mime") or "image/jpeg"

            if not data:
                continue

            content.append({
                "type": "image_url",
                "image_url": {
                    "url": f"data:{mime};base64,{data}",
                },
            })

        return HumanMessage(content=content)

    @staticmethod
    def _content_to_text(content) -> str:
        """把字符串或内容块列表统一提取成纯文本。"""
        if isinstance(content, str):
            return content

        if isinstance(content, list):
            parts: list[str] = []

            for block in content:
                if isinstance(block, str):
                    parts.append(block)
                elif (
                    isinstance(block, dict)
                    and block.get("type") == "text"
                ):
                    parts.append(str(block.get("text") or ""))

            return "".join(parts)

        return str(content)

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
                record = {
                    "role": "assistant",
                    "content": message.content,
                }

                usage = self._usage_from_message(message)

                if usage is not None:
                    record["usage"] = usage

                records.append(record)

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
                usage = record.get("usage")

                if isinstance(usage, dict):
                    messages.append(
                        AIMessage(
                            content=content,
                            additional_kwargs={"usage": usage},
                        )
                    )
                else:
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
        self.clear_pending_uploaded_files()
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
        if self.receive_manager.has_active_upload:
            raise RuntimeError("正在上传文件，暂不能新建对话")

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

    def reset_to_new_conversation(self) -> dict:
        """放弃当前内存会话并切换到新的空会话（不保存旧会话）。

        用于“删除当前正在使用的对话”场景：旧会话文件将被删除，
        内存上下文也必须清空，避免后续回答把旧文件重新写回来。
        """
        if self.receive_manager.has_active_upload:
            raise RuntimeError("正在上传文件，暂不能切换对话")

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
        if self.receive_manager.has_active_upload:
            raise RuntimeError("正在上传文件，暂不能切换对话")

        if self.history_store is None:
            raise RuntimeError("历史会话功能未启用")

        # 先读目标文件，读取失败时保持当前会话不变
        data = self.history_store.load_conversation(conversation_id)
        records = data.get("messages") or []

        if not self.save_current_conversation(strict=True):
            raise RuntimeError("当前会话保存失败，无法切换对话")

        self._apply_records(records)
        self.clear_pending_uploaded_files()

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
    # 刚上传文件的临时提示（仅用于下一轮推理）
    # --------------------------------------------------------

    def note_uploaded_file(
        self,
        file_name: str,
        stored_name: str,
        size: int = 0,
    ) -> None:
        """登记一个刚上传完成的会话文件，供下一轮推理提醒模型读取。"""
        stored_name = str(stored_name or "").strip()

        if not stored_name:
            return

        record = {
            "conversation_id": str(self.conversation_id or ""),
            "file_name": str(file_name or stored_name),
            "stored_name": stored_name,
            "size": int(size or 0),
        }

        with self.pending_uploaded_files_lock:
            # 同一会话附件重复登记时只保留最新一条。
            self.pending_uploaded_files = [
                item
                for item in self.pending_uploaded_files
                if item.get("stored_name") != stored_name
            ]
            self.pending_uploaded_files.append(record)

    def clear_pending_uploaded_files(self) -> None:
        with self.pending_uploaded_files_lock:
            self.pending_uploaded_files.clear()

    def take_pending_uploaded_files(self) -> list[dict]:
        """取出当前会话待提示的上传文件并清空列表。"""
        current_id = str(self.conversation_id or "")

        with self.pending_uploaded_files_lock:
            records = list(self.pending_uploaded_files)
            self.pending_uploaded_files.clear()

        return [
            item
            for item in records
            if str(item.get("conversation_id") or "") == current_id
        ]

    def _build_uploaded_files_hint(
        self,
        records: list[dict],
    ) -> str:
        """生成“本轮刚上传文件”的临时 SystemMessage 文案。"""
        if not records:
            return ""

        lines: list[str] = []

        for index, item in enumerate(records, start=1):
            shown_name = str(
                item.get("file_name")
                or item.get("stored_name")
                or ""
            )
            stored_name = str(item.get("stored_name") or "")
            size = int(item.get("size") or 0)

            if size > 0:
                size_mb = size / (1024 * 1024)
                lines.append(
                    f"{index}. {shown_name}"
                    f"（会话附件名：{stored_name}，"
                    f"{size_mb:.2f}MB）"
                )
            else:
                lines.append(
                    f"{index}. {shown_name}"
                    f"（会话附件名：{stored_name}）"
                )

        file_list = "\n".join(lines)

        return (
            "用户刚刚通过 App 在本对话上传了以下文件"
            "（已保存为当前会话附件）：\n"
            f"{file_list}\n\n"
            "请优先处理这些新上传的文件：直接使用 "
            "read_conversation_file 逐个读取（file_name 填上面的"
            "会话附件名）并综合理解后再回答；需要确认完整附件列表时可先"
            "调用 list_conversation_files。如果用户本轮消息比较含糊"
            "（如“理解一下”“解释一下”“看看这个”“这些文件”），"
            "应理解为针对这些新上传的文件，而不是历史对话中的旧内容。"
            "如果用户本轮问题与这些文件无关，可忽略本提示。"
        )

    # --------------------------------------------------------
    # 客户端工具（App 侧执行）
    # --------------------------------------------------------

    def try_begin_infer(self) -> bool:
        return self.infer_lock.acquire(blocking=False)

    def finish_infer(self) -> None:
        try:
            self.infer_lock.release()
        except RuntimeError:
            pass

    def run_chat(self, text: str) -> None:
        try:
            self.handle_chat(text)
        finally:
            self.finish_infer()

    def run_multimodal_hybrid(
        self,
        text: str,
        images: list[dict] | None = None,
    ) -> None:
        try:
            self.handle_multimodal_hybrid(text, images)
        finally:
            self.finish_infer()

    def _invoke_local_tool(
        self,
        name: str,
        args: dict,
        call_id: str = "",
    ):
        """在工具执行期间把当前会话和 call_id 放进上下文。

        进程级工具本身拿不到 UserSession；需要向客户端弹窗确认或
        发送实时进度的工具可以通过 tool_runtime 取到它们。
        """
        if name.startswith("dingtalk_"):
            # 仅在需要钉钉身份时加载认证模块，避免将它变成 Agent 启动依赖。
            from ding_talk_class.dingtalk_oauth import get_bound_identity

            binding = get_bound_identity(self.account_id)
            if binding is None:
                return json.dumps({
                    "success": False,
                    "need_dingtalk_login": True,
                    "error": (
                        "当前 App 账号未登录钉钉，只能使用 App 功能；"
                        "请先在连接设置中点击“通过钉钉登录绑定”。"
                    ),
                }, ensure_ascii=False)

            arg_name = _DINGTALK_BOUND_IDENTITY_ARGS.get(name)
            if arg_name:
                explicit_user_id = str(args.get(arg_name) or "").strip()
                bound_user_id = str(
                    binding.get("dingtalk_user_id") or ""
                ).strip()
                if explicit_user_id and explicit_user_id != bound_user_id:
                    return json.dumps({
                        "success": False,
                        "need_bound_dingtalk_identity": True,
                        "error": (
                            "当前钉钉工具只能使用已绑定的钉钉身份，"
                            "不能查询或操作其他钉钉账号。"
                        ),
                    }, ensure_ascii=False)

        session_token = current_session.set(self)
        call_token = current_tool_call_id.set(call_id)

        try:
            return self.tools.invoke(name, args)
        finally:
            current_tool_call_id.reset(call_token)
            current_session.reset(session_token)

    def _cancel_pending_client_tools(self, reason: str) -> None:
        with self.pending_client_tools_lock:
            items = list(self.pending_client_tools.values())
            self.pending_client_tools.clear()

        for record in items:
            record["result"] = (
                "ok=False\n"
                f"error={reason}\n"
                "stdout:\n\nstderr:\n"
            )
            record["event"].set()

    def resolve_client_tool_result(
        self,
        call_id: str,
        payload: dict,
    ) -> bool:
        result_text = self._format_client_tool_result(payload)

        with self.pending_client_tools_lock:
            record = self.pending_client_tools.get(call_id)

            if record is None:
                return False

            record["result"] = result_text
            record["event"].set()

        return True

    def _format_client_tool_result(self, payload: dict) -> str:
        max_chars = CLIENT_TOOL_MAX_OUTPUT_CHARS
        stdout = str(payload.get("stdout") or "")
        stderr = str(payload.get("stderr") or "")

        if len(stdout) > max_chars:
            stdout = stdout[:max_chars] + "\n...[stdout截断]"

        if len(stderr) > max_chars:
            stderr = stderr[:max_chars] + "\n...[stderr截断]"

        return (
            f"ok={bool(payload.get('ok'))}\n"
            f"exit_code={payload.get('exit_code')}\n"
            f"timed_out={bool(payload.get('timed_out'))}\n"
            f"duration_ms={payload.get('duration_ms')}\n"
            f"cwd={payload.get('cwd') or ''}\n"
            f"stdout:\n{stdout}\n\n"
            f"stderr:\n{stderr}"
        )

    def _execute_client_tool(
        self,
        call_id: str,
        name: str,
        args: dict,
        description: str = "",
    ) -> str:
        if not self.alive:
            return "ok=False\nerror=会话已关闭\nstdout:\n\nstderr:\n"

        waiter = threading.Event()
        record = {"event": waiter, "result": None}

        with self.pending_client_tools_lock:
            self.pending_client_tools[call_id] = record

        sent = self.send({
            "type": "tool_call_request",
            "call_id": call_id,
            "name": name,
            "description": description,
            "args": args or {},
        })

        if not sent:
            with self.pending_client_tools_lock:
                self.pending_client_tools.pop(call_id, None)

            return "ok=False\nerror=连接不可用\nstdout:\n\nstderr:\n"

        finished = waiter.wait(timeout=CLIENT_TOOL_TIMEOUT)

        with self.pending_client_tools_lock:
            rec = self.pending_client_tools.pop(call_id, record)

        if not self.alive:
            return "ok=False\nerror=会话已关闭\nstdout:\n\nstderr:\n"

        if not finished:
            return (
                "ok=False\n"
                f"error=客户端工具调用超时:{name}\n"
                "stdout:\n\nstderr:\n"
            )

        return str(rec.get("result") or "")

    # --------------------------------------------------------
    # 引擎侧工具：执行前请求客户端确认
    # --------------------------------------------------------

    def request_client_confirmation(
        self,
        name: str,
        title: str,
        text: str,
        details: str = "",
    ) -> str:
        """向客户端请求一次用户确认。

        返回：
            confirmed   —— 用户确认
            cancelled   —— 用户取消
            timeout     —— 等待超时
            unavailable —— 会话或连接不可用
        """
        if not self.alive:
            return "unavailable"

        call_id = str(uuid.uuid4())
        waiter = threading.Event()
        record = {
            "event": waiter,
            "status": "pending",
        }

        with self.pending_confirmations_lock:
            self.pending_confirmations[call_id] = record

        sent = self.send({
            "type": "tool_confirm_request",
            "call_id": call_id,
            "name": name,
            "title": title,
            "text": text,
            "details": details,
        })

        if not sent:
            with self.pending_confirmations_lock:
                self.pending_confirmations.pop(call_id, None)

            return "unavailable"

        finished = waiter.wait(timeout=CLIENT_CONFIRM_TIMEOUT)

        with self.pending_confirmations_lock:
            record = self.pending_confirmations.pop(
                call_id,
                record,
            )

        if not self.alive:
            return "unavailable"

        if not finished:
            logger.warning(
                f"user_id={self.user_id} 等待客户端确认超时 "
                f"name={name} call_id={call_id}"
            )
            return "timeout"

        return str(record.get("status") or "cancelled")

    def resolve_client_confirmation(
        self,
        call_id: str,
        confirmed: bool,
    ) -> bool:
        """接收客户端确认结果；找不到对应请求时返回 False。"""
        with self.pending_confirmations_lock:
            record = self.pending_confirmations.get(call_id)

            if record is None:
                return False

            record["status"] = (
                "confirmed" if confirmed else "cancelled"
            )
            record["event"].set()

        return True

    def _cancel_pending_confirmations(self, reason: str) -> None:
        """会话结束时，取消所有等待中的确认请求。"""
        with self.pending_confirmations_lock:
            records = list(self.pending_confirmations.values())
            self.pending_confirmations.clear()

        for record in records:
            record["status"] = "cancelled"
            record["event"].set()

        if records:
            logger.info(
                f"user_id={self.user_id} 已取消 "
                f"{len(records)} 个待确认请求：{reason}"
            )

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
        answer_text: str,
        total_usage: dict,
        served_model,
    ) -> None:
        """写入最终回答、记录日志并推送 response_done。"""
        self.messages.append(
            AIMessage(
                content=answer_text,
                additional_kwargs={"usage": dict(total_usage)},
            )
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

        self.send_engine_status("idle", "")

    # --------------------------------------------------------
    # LangGraph 单 Agent 工作流
    # --------------------------------------------------------

    def _build_agent_graph(self):
        """构建并编译单 Agent ReAct 状态图，供后续会话复用。"""
        builder = StateGraph(AgentState)

        builder.add_node("agent", self._call_model_node)
        builder.add_node("tools", self._tool_node)
        builder.add_node("too_many_tools", self._too_many_tools_node)

        builder.set_entry_point("agent")

        builder.add_conditional_edges(
            "agent",
            self._route_after_agent,
            {
                "tools": "tools",
                "too_many_tools": "too_many_tools",
                END: END,
            },
        )

        builder.add_edge("tools", "agent")
        builder.add_edge("too_many_tools", END)

        return builder.compile()

    def _call_model_node(self, state: AgentState) -> dict:
        """节点：调用模型，返回一条 AIMessage。"""
        response = self.llm_with_tools.invoke(state["messages"])
        return {"messages": [response]}

    def _execute_local_tool_with_activity(
        self,
        call_id: str,
        name: str,
        args: dict,
    ) -> str:
        """执行本地工具，并向客户端推送开始/进度/结束事件。"""
        show = should_display_tool(name)
        start = time.monotonic()

        if show:
            self.send_engine_tool_started(
                call_id,
                name,
                summarize_tool_args(name, args),
            )
            self.send_engine_status(
                "tool",
                f"正在执行：{tool_display_name(name)}…",
            )

        ok = True
        error = ""
        result_text = ""

        try:
            result = self._invoke_local_tool(
                name,
                args,
                call_id if show else "",
            )
            result_text = str(result)

            if result_indicates_failure(result_text):
                ok = False
        except Exception as exc:
            ok = False
            error = str(exc)
            result_text = f"工具执行失败：{exc}"
            logger.exception(
                f"user_id={self.user_id} 工具执行失败：{name}"
            )
        finally:
            if show:
                duration_ms = int(
                    (time.monotonic() - start) * 1000
                )

                self.send_engine_tool_finished(
                    call_id,
                    ok,
                    duration_ms,
                    summarize_tool_result(
                        name,
                        result_text,
                        ok,
                    ),
                    error,
                )
                self.send_engine_status(
                    "generating",
                    "正在生成回答…",
                )

        return result_text

    def _tool_node(self, state: AgentState) -> dict:
        """节点：执行本轮全部工具调用，并把结果回填到 ToolMessage。"""
        last_message = state["messages"][-1]
        tool_calls = getattr(last_message, "tool_calls", None) or []

        tool_messages: list[ToolMessage] = []

        for call in tool_calls:
            name = call.get("name") or ""
            args = dict(call.get("args") or {})
            call_id = call.get("id") or str(uuid.uuid4())

            try:
                executor = self.tools.executor_of(name)

                if executor == "client":
                    description = str(
                        args.pop("description", "") or ""
                    ).strip()

                    self.send_engine_status(
                        "tool",
                        f"等待客户端执行：{tool_display_name(name)}…",
                    )

                    try:
                        result_text = self._execute_client_tool(
                            call_id,
                            name,
                            args,
                            description,
                        )
                    finally:
                        self.send_engine_status(
                            "generating",
                            "正在生成回答…",
                        )
                else:
                    result_text = (
                        self._execute_local_tool_with_activity(
                            call_id,
                            name,
                            args,
                        )
                    )
            except Exception as exc:
                logger.exception(
                    f"user_id={self.user_id} 工具执行失败：{name}"
                )
                result_text = f"工具执行失败：{exc}"

            logger.info(
                f"user_id={self.user_id} 工具调用 "
                f"name={name} executor={self.tools.executor_of(name)} "
                f"result_len={len(result_text)}"
            )

            tool_messages.append(
                ToolMessage(
                    content=result_text,
                    tool_call_id=call.get("id"),
                )
            )

        return {
            "messages": tool_messages,
            "tool_rounds": int(state.get("tool_rounds", 0)) + 1,
        }

    def _route_after_agent(self, state: AgentState) -> str:
        """条件路由：无工具调用则结束；超过轮数则终止；否则执行工具。"""
        last_message = state["messages"][-1]
        tool_calls = getattr(last_message, "tool_calls", None) or []

        if not tool_calls:
            return END

        if int(state.get("tool_rounds", 0)) >= MAX_TOOL_ROUNDS:
            return "too_many_tools"

        return "tools"

    def _too_many_tools_node(self, state: AgentState) -> dict:
        """节点：工具调用轮数超限，写入错误状态并结束。"""
        logger.warning(
            f"user_id={self.user_id} 工具调用轮数超限，"
            f"tool_rounds={state.get('tool_rounds', 0)}"
        )

        return {
            "error": "工具调用轮数超限，已终止本轮",
        }

    def handle_chat(self, text: str) -> None:
        """执行一轮推理：支持按需调用工具，流式推送最终回答。"""
        if not self.alive:
            return

        # RAG 知识库检索（带客户端可视化）
        rag_context = self._build_rag_context_with_activity(text)

        # 记录本轮用户消息的位置；失败时从这里截断，保持上下文干净
        history_index = len(self.messages)
        self.messages.append(HumanMessage(content=text))

        if not self.send({"type": "response_started"}):
            del self.messages[history_index:]
            return

        self.send_engine_status("thinking", "正在推理…")

        # 构造本轮实际送给模型的上下文：
        # 参考资料 / 刚上传文件提示作为临时 SystemMessage
        # 插在当前问题之前，只用于本次推理，不写入永久历史
        uploaded_files_hint = self._build_uploaded_files_hint(
            self.take_pending_uploaded_files()
        )

        input_messages = list(self.messages)
        if rag_context:
            input_messages.insert(
                len(input_messages) - 1,
                SystemMessage(
                    content=(
                        "以下是与用户问题相关的参考资料，"
                        "请结合资料回答；若资料与问题无关可忽略：\n\n"
                        f"{rag_context}"
                    )
                ),
            )

        if uploaded_files_hint:
            input_messages.insert(
                len(input_messages) - 1,
                SystemMessage(content=uploaded_files_hint),
            )

        total_usage = {
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "total_tokens": 0,
        }
        served_model = None
        final_state = None
        first_delta_sent = False

        try:
            # LangGraph 单 Agent 循环：
            # messages 模式用于实时推送 token，values 模式用于拿最终状态
            for mode, payload in self.app.stream(
                {
                    "messages": input_messages,
                    "tool_rounds": 0,
                    "error": None,
                },
                config={
                    "recursion_limit": MAX_TOOL_ROUNDS * 2 + 5,
                },
                stream_mode=["messages", "values"],
            ):
                if not self.alive:
                    return

                if mode == "values":
                    final_state = payload
                    continue

                if mode != "messages":
                    continue

                chunk, metadata = payload

                # 只处理 agent 节点的模型输出，忽略工具节点消息
                if metadata.get("langgraph_node") != "agent":
                    continue

                # 累加 token 用量
                self._accumulate_usage(chunk, total_usage)

                # 记录接口实际返回的模型标识
                response_metadata = (
                    getattr(chunk, "response_metadata", None) or {}
                )
                model_name = (
                    response_metadata.get("model_name")
                    or response_metadata.get("model")
                )

                if model_name:
                    served_model = model_name

                # 实时推送文本增量
                content = chunk.content

                if isinstance(content, str) and content:
                    if not first_delta_sent:
                        self.send_engine_status(
                            "generating",
                            "正在生成回答…",
                        )
                        first_delta_sent = True

                    if not self._send_delta(content):
                        return

            if not self.alive:
                return

            if final_state is None:
                raise RuntimeError("图执行结束但没有最终状态")

            error_message = final_state.get("error")

            # 超过最大轮数仍无最终回答 → 终止本轮
            if error_message:
                logger.warning(
                    f"user_id={self.user_id} {error_message}"
                )

                del self.messages[history_index:]

                self.send_engine_status("idle", "")
                self.send({
                    "type": "error",
                    "message": error_message,
                })
                return

            # 图执行完毕，最后一条应为不带 tool_calls 的最终 AIMessage
            final_message = final_state["messages"][-1]

            if (
                not isinstance(final_message, AIMessage)
                or getattr(final_message, "tool_calls", None)
            ):
                raise RuntimeError("图执行结束但没有获得最终回答")

            answer_text = final_message.content

            if not isinstance(answer_text, str):
                answer_text = str(answer_text)

            self._finalize_answer(
                answer_text,
                total_usage,
                served_model,
            )

        except Exception as exc:
            logger.exception(
                f"user_id={self.user_id} 模型请求失败"
            )

            del self.messages[history_index:]

            self.send_engine_status("idle", "")
            self.send({
                "type": "error",
                "message": str(exc),
            })

    def _save_incoming_images(
        self,
        images: list[dict] | None,
    ) -> list[dict]:
        """把 App 发来的图片保存到当前会话 .files，供表单附件使用。"""
        if self.history_store is None or not self.conversation_id:
            return []

        files_dir = self.history_store.files_dir(
            self.conversation_id
        )

        saved: list[dict] = []

        for image in images or []:
            if not isinstance(image, dict):
                continue

            data_b64 = image.get("data") or ""

            if not data_b64:
                continue

            try:
                raw = base64.b64decode(data_b64, validate=True)
            except Exception:
                continue

            try:
                saved.append(
                    save_image_attachment(
                        files_dir=files_dir,
                        file_name=str(
                            image.get("name") or "image.png"
                        ),
                        mime=str(
                            image.get("mime") or "image/png"
                        ),
                        data=raw,
                    )
                )
            except Exception:
                logger.exception(
                    f"user_id={self.user_id} "
                    "保存 App 图片失败"
                )

        return saved

    # --------------------------------------------------------
    # 多模态图片分批（超出单次请求体上限时使用）
    # --------------------------------------------------------

    @staticmethod
    def _image_raw_bytes(image: dict) -> int:
        """估算/读取单张图片解码后的原始字节数。"""
        raw_bytes = image.get("raw_bytes")

        if isinstance(raw_bytes, int) and raw_bytes > 0:
            return raw_bytes

        data = image.get("data") or ""

        if not isinstance(data, str):
            return 0

        return (len(data) * 3) // 4

    def _split_image_batches(
        self,
        images: list[dict],
        max_bytes: int,
    ) -> list[list[dict]]:
        """按原始字节预算把图片拆成多批；单张超限时单独成批。"""
        batches: list[list[dict]] = []
        current: list[dict] = []
        current_bytes = 0

        for image in images:
            size = self._image_raw_bytes(image)

            if current and current_bytes + size > max_bytes:
                batches.append(current)
                current = []
                current_bytes = 0

            current.append(image)
            current_bytes += size

        if current:
            batches.append(current)

        return batches

    def _analyze_multimodal_batches(
        self,
        text: str,
        batches: list[list[dict]],
        total_usage: dict,
    ) -> str:
        """按批调用模型提取图片信息，返回各批记录供最终汇总。

        分批调用不绑定工具，只做图片内容记录；最终回答仍由
        带工具的 LangGraph 流程根据这些记录生成。
        """
        total_images = sum(len(batch) for batch in batches)
        question = text.strip() or "请描述这些图片。"
        history = list(self.messages[:-1])
        parts: list[str] = []
        seen = 0

        for batch_index, batch in enumerate(batches, start=1):
            if not self.alive:
                return ""

            start_no = seen + 1
            end_no = seen + len(batch)
            seen = end_no

            self.send_engine_status(
                "thinking",
                f"正在分批分析图片（第 {batch_index}/"
                f"{len(batches)} 批）…",
            )

            prompt = (
                f"用户本轮一共发送了 {total_images} 张图片，"
                f"这里是其中的第 {start_no}-{end_no} 张"
                f"（第 {batch_index}/{len(batches)} 批）。\n"
                f"用户的问题或指令：{question}\n"
                "请只针对这一批图片进行观察，提取与用户问题相关的"
                "信息（如图片中的文字、界面、表格、数据、物体等），"
                "用条理清晰的中文记录，供后续与其他批次的结果一起"
                "汇总。不要调用工具，也不要直接回答用户问题。"
            )

            content: list[dict] = [
                {"type": "text", "text": prompt},
            ]

            for image in batch:
                data = image.get("data") or ""
                mime = image.get("mime") or "image/jpeg"

                if not data:
                    continue

                content.append({
                    "type": "image_url",
                    "image_url": {
                        "url": f"data:{mime};base64,{data}",
                    },
                })

            messages = history + [HumanMessage(content=content)]
            response = self.llm.invoke(messages)

            if not self.alive:
                return ""

            self._accumulate_usage(response, total_usage)

            part_text = self._content_to_text(
                getattr(response, "content", "")
            ).strip()

            parts.append(
                f"【第 {batch_index} 批：第 {start_no}-{end_no} 张】\n"
                f"{part_text}"
            )

            logger.info(
                f"user_id={self.user_id} 图片分批分析完成 "
                f"batch={batch_index}/{len(batches)} "
                f"images={len(batch)} chars={len(part_text)}"
            )

        return "\n\n".join(parts)

    def handle_multimodal_hybrid(
        self,
        text: str,
        images: list[dict] | None = None,
    ) -> None:
        """执行一轮多模态推理：文本 + 图片送入模型，流式返回文本。"""
        if not self.alive:
            return

        self._save_incoming_images(images)

        display_text = text.strip() or "请描述这张图片。"

        # RAG 只用文本检索，图片不参与向量检索
        rag_context = self._build_rag_context_with_activity(
            display_text
        )

        # 永久历史只放文本，避免把 Base64 写进会话文件
        history_index = len(self.messages)
        self.messages.append(
            HumanMessage(content=display_text)
        )

        # 本轮真正送给模型的消息：把最后一条替换成多模态内容
        input_messages = list(self.messages)
        input_messages[-1] = self._build_multimodal_message(
            text,
            images,
        )

        # 图片总量超过单次请求预算时，拆分为多批分别请求模型，
        # 避免触发上游请求体大小限制（如 DeepSeek 的 48MiB）。
        valid_images = [
            image
            for image in (images or [])
            if isinstance(image, dict) and image.get("data")
        ]
        image_batches: list[list[dict]] = []

        if (
            len(valid_images) > 1
            and sum(
                self._image_raw_bytes(image)
                for image in valid_images
            ) > MULTIMODAL_BATCH_MAX_BYTES
        ):
            image_batches = self._split_image_batches(
                valid_images,
                MULTIMODAL_BATCH_MAX_BYTES,
            )

        if rag_context:
            input_messages.insert(
                len(input_messages) - 1,
                SystemMessage(
                    content=(
                        "以下是与用户问题相关的参考资料，"
                        "请结合资料回答；若资料与问题无关可忽略：\n\n"
                        f"{rag_context}"
                    )
                ),
            )

        if not self.send({"type": "response_started"}):
            del self.messages[history_index:]
            return

        self.send_engine_status("thinking", "正在推理…")

        # 本轮刚上传的文件（若图文混发）同样以临时 SystemMessage 提示模型。
        uploaded_files_hint = self._build_uploaded_files_hint(
            self.take_pending_uploaded_files()
        )

        if uploaded_files_hint:
            input_messages.insert(
                len(input_messages) - 1,
                SystemMessage(content=uploaded_files_hint),
            )

        total_usage = {
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "total_tokens": 0,
        }
        served_model = None
        final_state = None
        first_delta_sent = False

        try:
            if len(image_batches) > 1:
                self.send_engine_status(
                    "thinking",
                    f"正在分批分析 {len(valid_images)} 张图片"
                    f"（共 {len(image_batches)} 批）…",
                )

                batch_notes = self._analyze_multimodal_batches(
                    display_text,
                    image_batches,
                    total_usage,
                )

                if not self.alive:
                    return

                # 最终汇总只用文本：原始图片已分批查看，避免再次
                # 构造超大请求；永久历史仍然只保存 display_text。
                input_messages = list(self.messages)

                if rag_context:
                    input_messages.insert(
                        len(input_messages) - 1,
                        SystemMessage(
                            content=(
                                "以下是与用户问题相关的参考资料，"
                                "请结合资料回答；若资料与问题无关可忽略：\n\n"
                                f"{rag_context}"
                            )
                        ),
                    )

                input_messages.insert(
                    len(input_messages) - 1,
                    SystemMessage(
                        content=(
                            "以下是你对用户本轮发送的图片分批查看后"
                            "得到的记录（图片共 "
                            f"{len(valid_images)} 张，分 "
                            f"{len(image_batches)} 批）。请结合这些记录"
                            "和用户问题生成最终回答；若记录与问题无关可忽略：\n\n"
                            f"{batch_notes}"
                        )
                    ),
                )

                if uploaded_files_hint:
                    input_messages.insert(
                        len(input_messages) - 1,
                        SystemMessage(content=uploaded_files_hint),
                    )

                self.send_engine_status(
                    "generating",
                    "正在汇总生成回答…",
                )

            for mode, payload in self.app.stream(
                {
                    "messages": input_messages,
                    "tool_rounds": 0,
                    "error": None,
                },
                config={
                    "recursion_limit": MAX_TOOL_ROUNDS * 2 + 5,
                },
                stream_mode=["messages", "values"],
            ):
                if not self.alive:
                    return

                if mode == "values":
                    final_state = payload
                    continue

                if mode != "messages":
                    continue

                chunk, metadata = payload

                # 只处理 agent 节点的模型输出
                if metadata.get("langgraph_node") != "agent":
                    continue

                self._accumulate_usage(chunk, total_usage)

                response_metadata = (
                    getattr(chunk, "response_metadata", None) or {}
                )
                model_name = (
                    response_metadata.get("model_name")
                    or response_metadata.get("model")
                )

                if model_name:
                    served_model = model_name

                content = chunk.content

                if isinstance(content, str):
                    delta_text = content
                else:
                    delta_text = self._content_to_text(content)

                if delta_text:
                    if not first_delta_sent:
                        self.send_engine_status(
                            "generating",
                            "正在生成回答…",
                        )
                        first_delta_sent = True

                    if not self._send_delta(delta_text):
                        return

            if not self.alive:
                return

            if final_state is None:
                raise RuntimeError("图执行结束但没有最终状态")

            error_message = final_state.get("error")

            if error_message:
                logger.warning(
                    f"user_id={self.user_id} {error_message}"
                )

                del self.messages[history_index:]

                self.send_engine_status("idle", "")
                self.send({
                    "type": "error",
                    "message": error_message,
                })
                return

            final_message = final_state["messages"][-1]

            if (
                not isinstance(final_message, AIMessage)
                or getattr(final_message, "tool_calls", None)
            ):
                raise RuntimeError("图执行结束但没有获得最终回答")

            answer_text = self._content_to_text(
                final_message.content
            )

            self._finalize_answer(
                answer_text,
                total_usage,
                served_model,
            )

        except Exception as exc:
            logger.exception(
                f"user_id={self.user_id} 多模态模型请求失败"
            )

            del self.messages[history_index:]

            self.send_engine_status("idle", "")
            self.send({
                "type": "error",
                "message": str(exc),
            })

    def close(self) -> None:
        self._cancel_pending_confirmations("会话关闭")
        self.receive_manager.abort("会话关闭")
        try:
            # 在清理阶段单独处理通知模块的加载异常，确保会话仍能关闭。
            from ding_talk_class.ding_talk_approval_notifier import (
                unregister_session,
            )

            unregister_session(self.account_id, self)
        except Exception:
            logger.exception("注销审批通知会话失败")
        self.alive = False
        self.messages.clear()
