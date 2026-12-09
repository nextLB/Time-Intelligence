"""钉钉 OA 审批工具（引擎侧）。

复用 ding_talk_class/ding_talk_mcp_tools.py 中已有的 async 工具函数，
不在引擎里重写钉钉 OpenAPI 调用逻辑。

因为引擎的 ToolRegistry / LangGraph 工具节点是同步执行，
这里用一条独立的后台事件循环线程桥接 async 调用：
    - 所有钉钉协程都提交到同一个 loop，避免 asyncio.Lock
      在不同 loop 之间绑定导致的问题；
    - 工具本身仍是同步 LangChain BaseTool，可直接注册进注册表。

执行审批前会通过 UserSession.request_client_confirmation()
请求 App 弹窗确认；用户取消或超时不会真正提交。
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
from typing import Any

from langchain_core.tools import tool

from config import (
    DINGTALK_CLIENT_ID,
    DINGTALK_CLIENT_SECRET,
    DINGTALK_ORIGINATOR_DEPT_ID,
    DINGTALK_ORIGINATOR_USER_ID,
    DINGTALK_TIMEOUT,
)
from tool_runtime import current_session


logger = logging.getLogger("agent_engine")


# ============================================================
# 后台事件循环
# ============================================================

_loop: asyncio.AbstractEventLoop | None = None
_loop_lock = threading.Lock()


def _get_loop() -> asyncio.AbstractEventLoop:
    """懒加载并返回后台事件循环（进程内单例）。"""
    global _loop

    with _loop_lock:
        if _loop is None:
            loop = asyncio.new_event_loop()

            threading.Thread(
                target=loop.run_forever,
                name="dingtalk-mcp-loop",
                daemon=True,
            ).start()

            _loop = loop

        return _loop


def _run_async(coro, timeout: float) -> Any:
    """把协程提交到后台 loop，并同步等待结果。"""
    future = asyncio.run_coroutine_threadsafe(coro, _get_loop())
    return future.result(timeout=timeout)


def _load_submit_test_form_one():
    """懒加载 MCP 工具函数，避免引擎启动时强依赖 mcp 包。"""
    from ding_talk_class.ding_talk_mcp_tools import (
        dingtalk_submit_test_form_one as submit_test_form_one,
    )

    return submit_test_form_one


def _json_result(payload: dict) -> str:
    return json.dumps(payload, ensure_ascii=False)


# ============================================================
# 工具：提交“MCP联调测试一”审批
# ============================================================

@tool
def dingtalk_submit_test_form_one(
    reason: str,
    test_note: str,
    originator_user_id: str = "",
    dept_id: int = 0,
) -> str:
    """提交钉钉“MCP联调测试一”审批表单。

    当用户说“帮我提交一个测试审批表单一”“帮我提交一个 MCP 联调
    测试表单一”“发起一个 MCP 联调测试审批”等时调用本工具。

    参数说明：
    - reason：申请事由；用户没有提供时，先向用户询问。
    - test_note：测试说明；用户没有提供时，先向用户询问。
      如果用户明确要求留空，可以用“（未填写）”占位，
      因为钉钉接口要求该字段非空。
    - originator_user_id：钉钉 userId（不是手机号，也不是姓名）。
      留空时使用系统配置的默认发起人；默认发起人也没有时，
      工具会返回 need_originator_user_id，请向用户索要。
    - dept_id：钉钉部门 ID。小于等于 0 时使用系统配置的默认部门。

    确认规则：
    - 调用本工具后，App 会弹窗展示发起人、部门、申请事由和测试说明；
    - 只有用户在弹窗中点击确认，才会真正提交；
    - 用户取消或确认超时，审批不会提交。
    """
    reason = str(reason or "").strip()
    test_note = str(test_note or "").strip()
    originator_user_id = str(originator_user_id or "").strip()

    try:
        dept_id = int(dept_id or 0)
    except (TypeError, ValueError):
        return _json_result({
            "success": False,
            "error": "dept_id 必须是整数",
        })

    if not reason:
        return _json_result({
            "success": False,
            "need_reason": True,
            "message": (
                "请先向用户询问“申请事由”，拿到后再调用本工具。"
            ),
        })

    if not test_note:
        return _json_result({
            "success": False,
            "need_test_note": True,
            "message": (
                "请先向用户询问“测试说明”，拿到后再调用本工具；"
                "如果用户明确要求留空，可以用“（未填写）”占位。"
            ),
        })

    uid = originator_user_id or DINGTALK_ORIGINATOR_USER_ID

    if not uid:
        return _json_result({
            "success": False,
            "need_originator_user_id": True,
            "message": (
                "请先向用户询问钉钉 userId（不是手机号，也不是姓名），"
                "拿到后再调用本工具。"
            ),
        })

    if dept_id <= 0:
        dept_id = DINGTALK_ORIGINATOR_DEPT_ID

    if dept_id <= 0:
        return _json_result({
            "success": False,
            "need_dept_id": True,
            "message": (
                "请先向用户询问钉钉部门 ID，拿到后再调用本工具。"
            ),
        })

    if not DINGTALK_CLIENT_ID or not DINGTALK_CLIENT_SECRET:
        return _json_result({
            "success": False,
            "error": (
                "钉钉应用未配置：请检查 config.py 中的 "
                "DINGTALK_CLIENT_ID / DINGTALK_CLIENT_SECRET。"
            ),
        })

    session = current_session.get()

    if session is None:
        return _json_result({
            "success": False,
            "error": (
                "当前工具不在用户会话上下文中，"
                "无法请求 App 弹窗确认。"
            ),
        })

    details = (
        f"发起人钉钉 userId：{uid}\n"
        f"部门 ID：{dept_id}\n"
        f"申请事由：{reason}\n"
        f"测试说明：{test_note}"
    )

    status = session.request_client_confirmation(
        name="dingtalk_submit_test_form_one",
        title="确认提交钉钉审批",
        text="即将提交钉钉“MCP联调测试一”审批，请确认以下信息：",
        details=details,
    )

    if status != "confirmed":
        messages = {
            "cancelled": "用户取消了提交，审批未提交。",
            "timeout": "等待用户确认超时，审批未提交。",
            "unavailable": "客户端不可用，审批未提交。",
        }

        return _json_result({
            "success": False,
            "cancelled": status == "cancelled",
            "message": messages.get(
                status,
                "用户未确认，审批未提交。",
            ),
        })

    os.environ["DINGTALK_CLIENT_ID"] = DINGTALK_CLIENT_ID
    os.environ["DINGTALK_CLIENT_SECRET"] = DINGTALK_CLIENT_SECRET

    try:
        submit_test_form_one = _load_submit_test_form_one()

        result = _run_async(
            submit_test_form_one(
                originator_user_id=uid,
                dept_id=dept_id,
                reason=reason,
                test_note=test_note,
                confirmed=True,
            ),
            timeout=DINGTALK_TIMEOUT + 60,
        )
    except Exception as exc:
        logger.exception(
            "钉钉审批提交失败 "
            f"uid={uid} dept_id={dept_id}"
        )
        return _json_result({
            "success": False,
            "error": f"钉钉审批提交失败：{exc}",
        })

    logger.info(
        "钉钉审批提交成功 "
        f"uid={uid} dept_id={dept_id} "
        f"instanceId={result.get('instanceId') if isinstance(result, dict) else None}"
    )

    return _json_result(result)
