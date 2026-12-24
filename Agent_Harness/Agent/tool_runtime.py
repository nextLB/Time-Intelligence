"""工具执行上下文。

引擎的工具体注册表是进程级单例，工具函数本身拿不到当前
UserSession。这里用 contextvars 在会话推理线程内暴露当前会话，
供需要与客户端交互的工具（例如执行前弹窗确认）使用。

同时提供工具展示名、参数摘要、结果摘要和实时进度发送，
用于客户端在聊天区显示“引擎执行”卡片。
"""

import json
from contextvars import ContextVar


# 当前正在执行工具的 UserSession；仅在会话推理线程内有效。
current_session: ContextVar = ContextVar(
    "current_session",
    default=None,
)

# 当前正在执行工具的 call_id；用于把实时进度关联到工具卡片。
current_tool_call_id: ContextVar = ContextVar(
    "current_tool_call_id",
    default="",
)


TOOL_DISPLAY_NAMES = {
    "list_my_tasks": "查询我的待办",
    "get_current_datetime": "当前时间",
    "web_search": "联网搜索",
    "fetch_page": "网页抓取",
    "run_windows_command": "Windows 命令",
    "rag_search": "知识库检索",
    "dingtalk_submit_test_form_one": "提交钉钉审批",
    "dingtalk_list_pending_approvals": "查询钉钉待审批",
    "dingtalk_execute_approval_task": "钉钉审批操作",
    "dingtalk_set_identity": "设置钉钉身份",
    "dingtalk_search_user_by_name": "钉钉通讯录搜索",
    "dingtalk_get_user_detail": "钉钉用户详情",
    "dingtalk_list_user_visible_approval_templates": "钉钉审批模板",
    "dingtalk_get_approval_form_schema": "钉钉表单结构",
    "dingtalk_find_approval_form_by_name": "钉钉通用表单查询",
    "dingtalk_submit_general_form": "提交钉钉通用表单",
    "list_conversation_files": "会话附件列表",
    "read_conversation_file": "读取会话文件",
}


# 这些工具太快或太琐碎，不单独显示卡片。
SILENT_TOOLS = {
    "get_current_datetime",
}


_ARG_KEYS = {
    "list_my_tasks": ("source", "status", "limit"),
    "web_search": ("query", "freshness"),
    "fetch_page": ("url",),
    "rag_search": ("query",),
    "dingtalk_submit_test_form_one": (
        "originator_user_id",
        "dept_id",
        "reason",
    ),
    "dingtalk_list_pending_approvals": (
        "user_id",
        "process_codes",
        "days",
    ),
    "dingtalk_execute_approval_task": (
        "process_instance_id",
        "task_id",
        "result",
    ),
    "dingtalk_set_identity": (
        "user_id",
        "dept_id",
        "clear",
    ),
    "dingtalk_search_user_by_name": ("query_word",),
    "dingtalk_get_user_detail": ("user_id",),
    "dingtalk_list_user_visible_approval_templates": (
        "user_id",
        "display_limit",
    ),
    "dingtalk_get_approval_form_schema": (
        "process_code",
        "detail_mode",
        "save",
    ),
    "dingtalk_find_approval_form_by_name": (
        "form_name",
        "exact_match",
        "user_id",
    ),
    "dingtalk_submit_general_form": (
        "form_name",
        "process_code",
        "originator_user_id",
        "dept_id",
    ),
    "list_conversation_files": (),
    "read_conversation_file": (
        "file_name",
        "start_page",
        "end_page",
        "sheet_name",
        "start_char",
    ),
}


def should_display_tool(name: str) -> bool:
    """判断某个工具是否需要在客户端显示执行卡片。"""
    return name not in SILENT_TOOLS


def tool_display_name(name: str) -> str:
    """返回工具的中文展示名；未知工具直接返回原名。"""
    return TOOL_DISPLAY_NAMES.get(name, name)


def _short(value, limit: int = 120) -> str:
    try:
        if isinstance(value, (dict, list)):
            text = json.dumps(value, ensure_ascii=False)
        else:
            text = str(value)
    except Exception:
        return ""

    text = " ".join(text.split())

    if len(text) > limit:
        text = text[:limit] + "…"

    return text


def summarize_tool_args(name: str, args) -> str:
    """只保留关键参数，避免把完整参数塞进界面。"""
    if not isinstance(args, dict):
        return ""

    keys = _ARG_KEYS.get(name)

    if keys:
        pairs = [
            (key, args[key])
            for key in keys
            if key in args and args[key] not in (None, "")
        ]
    else:
        pairs = list(args.items())[:3]

    text = "，".join(
        f"{key}={_short(value)}"
        for key, value in pairs
    )

    return _short(text, 200)


def result_indicates_failure(result_text: str) -> bool:
    """识别工具自身返回的 success=false（非异常）。"""
    text = str(result_text or "").strip()

    if not text:
        return False

    try:
        data = json.loads(text)
    except (TypeError, ValueError):
        return False

    return (
        isinstance(data, dict)
        and data.get("success") is False
    )


def summarize_tool_result(
    name: str,
    result_text: str,
    ok: bool,
) -> str:
    """从工具结果中提取关键信息，供卡片展示。"""
    text = str(result_text or "").strip()

    try:
        data = json.loads(text)
    except (TypeError, ValueError):
        data = None

    if isinstance(data, dict) and data.get("success") is False:
        message = (
            data.get("message")
            or data.get("error")
            or "未成功"
        )
        return _short(message, 160)

    if not ok:
        return "执行失败"

    if not text:
        return "完成"

    if not isinstance(data, dict):
        return _short(text, 160)

    parts: list[str] = []

    for key in (
        "message",
        "instanceId",
        "count",
        "found",
        "matchCount",
        "stage",
        "cancelled",
    ):
        value = data.get(key)

        if value is None or value == "":
            continue

        if key == "cancelled" and not value:
            continue

        parts.append(f"{key}={_short(value)}")

    if not parts:
        return "完成"

    return _short("，".join(parts), 160)


def emit_tool_progress(
    text: str,
    is_stderr: bool = False,
) -> None:
    """工具内部发送实时进度；不在会话上下文时静默忽略。"""
    session = current_session.get()
    call_id = current_tool_call_id.get()

    if session is None or not call_id:
        return

    try:
        session.send_engine_tool_progress(
            call_id,
            text,
            is_stderr,
        )
    except Exception:
        pass


__all__ = [
    "current_session",
    "current_tool_call_id",
    "TOOL_DISPLAY_NAMES",
    "SILENT_TOOLS",
    "should_display_tool",
    "tool_display_name",
    "summarize_tool_args",
    "result_indicates_failure",
    "summarize_tool_result",
    "emit_tool_progress",
]
