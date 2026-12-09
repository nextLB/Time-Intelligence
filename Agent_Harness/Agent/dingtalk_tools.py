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
    DINGTALK_ORIGINATOR_USER_ID,
    DINGTALK_PENDING_DAYS,
    DINGTALK_QUERY_TIMEOUT,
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


def _load_mcp_module():
    """懒加载钉钉 MCP 工具模块，避免引擎启动时强依赖 mcp 包。"""
    from ding_talk_class import ding_talk_mcp_tools

    return ding_talk_mcp_tools


def _prepare_env() -> None:
    """把 config.py 中的钉钉凭证同步到进程环境变量。"""
    os.environ["DINGTALK_CLIENT_ID"] = DINGTALK_CLIENT_ID
    os.environ["DINGTALK_CLIENT_SECRET"] = DINGTALK_CLIENT_SECRET


def _json_result(payload: dict) -> str:
    return json.dumps(payload, ensure_ascii=False)


def _resolve_user_id(user_id: str) -> str:
    """用户没传时回退到 config 里的默认钉钉 userId。"""
    return str(user_id or "").strip() or DINGTALK_ORIGINATOR_USER_ID


def _compact_form_values(values) -> list[dict]:
    """把表单字段精简成 name/value，避免把整份详情塞给模型。"""
    if not isinstance(values, list):
        return []

    compact: list[dict] = []

    for item in values:
        if not isinstance(item, dict):
            continue

        value = item.get("value") or ""

        if isinstance(value, str) and len(value) > 500:
            value = value[:500] + "…"

        compact.append({
            "name": item.get("name") or "",
            "value": value,
        })

    return compact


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
      留空时优先使用账号保存的钉钉身份；没有保存时使用系统默认；
      两者都没有时，工具会返回 need_originator_user_id，请向用户索要。
    - dept_id：钉钉部门 ID。小于等于 0 时优先使用账号保存的部门，
      没有保存时使用系统配置的默认部门。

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

    if not DINGTALK_CLIENT_ID or not DINGTALK_CLIENT_SECRET:
        return _json_result({
            "success": False,
            "error": (
                "钉钉应用未配置：请检查 config.py 或 .env 中的 "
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

    uid = session.resolve_dingtalk_user_id(originator_user_id)

    if not uid:
        return _json_result({
            "success": False,
            "need_originator_user_id": True,
            "message": (
                "请先向用户询问钉钉 userId（不是手机号，也不是姓名），"
                "拿到后再调用本工具。"
            ),
        })

    dept_id = session.resolve_dingtalk_dept_id(dept_id)

    if dept_id <= 0:
        return _json_result({
            "success": False,
            "need_dept_id": True,
            "message": (
                "请先向用户询问钉钉部门 ID，拿到后再调用本工具。"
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

    _prepare_env()

    try:
        mcp_tools = _load_mcp_module()

        result = _run_async(
            mcp_tools.dingtalk_submit_test_form_one(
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


# ============================================================
# 工具：查询待审批任务
# ============================================================

@tool
def dingtalk_list_pending_approvals(
    user_id: str = "",
    process_codes: list[str] | None = None,
    days: int = 0,
) -> str:
    """查询指定钉钉用户的待处理审批任务。

    当用户说“看看我的待审批”“我有哪些待处理审批”
    “查一下待审批的钉钉审批”等时调用本工具。

    参数说明：
    - user_id：钉钉 userId（不是手机号，也不是姓名）。
      留空时优先使用账号保存的钉钉身份；没有保存时使用系统默认。
    - process_codes：要查询的审批模板 processCode 列表。
      留空时只查询“MCP联调测试一”模板。
    - days：查询最近多少天的运行中审批，范围 1-120；
      传 0 或留空时使用系统配置的默认天数。

    返回：
    - success、count、items、truncated；
    - items 每项包含 title、processInstanceId、taskId、
      actionerUserId、originatorUserId、originatorDeptName、
      taskCreateTime、formComponentValues。
    """
    session = current_session.get()

    if session is not None:
        uid = session.resolve_dingtalk_user_id(user_id)
    else:
        uid = _resolve_user_id(user_id)

    if not uid:
        return _json_result({
            "success": False,
            "need_user_id": True,
            "message": (
                "请先向用户询问钉钉 userId（不是手机号，也不是姓名），"
                "拿到后再调用本工具。"
            ),
        })

    if isinstance(process_codes, str):
        process_codes = [
            part.strip()
            for part in process_codes.split(",")
            if part.strip()
        ]

    if not isinstance(process_codes, list):
        process_codes = []

    codes = [
        str(code).strip()
        for code in process_codes
        if str(code).strip()
    ]

    mcp_tools = _load_mcp_module()

    if not codes:
        codes = [mcp_tools.TEST_FORM_ONE_PROCESS_CODE]

    try:
        days = int(days or 0)
    except (TypeError, ValueError):
        return _json_result({
            "success": False,
            "error": "days 必须是整数",
        })

    if days <= 0:
        days = DINGTALK_PENDING_DAYS

    if not 1 <= days <= 120:
        return _json_result({
            "success": False,
            "error": "days 必须在 1 到 120 之间",
        })

    if not DINGTALK_CLIENT_ID or not DINGTALK_CLIENT_SECRET:
        return _json_result({
            "success": False,
            "error": (
                "钉钉应用未配置：请检查 config.py 或 .env 中的 "
                "DINGTALK_CLIENT_ID / DINGTALK_CLIENT_SECRET。"
            ),
        })

    _prepare_env()

    try:
        result = _run_async(
            mcp_tools.dingtalk_list_pending_approvals(
                user_id=uid,
                process_codes=codes,
                days=days,
            ),
            timeout=DINGTALK_QUERY_TIMEOUT,
        )
    except Exception as exc:
        logger.exception(
            "查询钉钉待审批失败 "
            f"user_id={uid} process_codes={codes}"
        )
        return _json_result({
            "success": False,
            "error": f"查询钉钉待审批失败：{exc}",
        })

    items = result.get("items") if isinstance(result, dict) else None

    if not isinstance(items, list):
        items = []

    display_items: list[dict] = []

    for item in items[:20]:
        if not isinstance(item, dict):
            continue

        display_items.append({
            "title": item.get("title") or "",
            "processInstanceId": item.get("processInstanceId") or "",
            "taskId": item.get("taskId"),
            "actionerUserId": uid,
            "originatorUserId": item.get("originatorUserId") or "",
            "originatorDeptName": item.get("originatorDeptName") or "",
            "taskCreateTime": item.get("taskCreateTime"),
            "formComponentValues": _compact_form_values(
                item.get("formComponentValues")
            ),
        })

    logger.info(
        "钉钉待审批查询成功 "
        f"user_id={uid} count={len(items)} "
        f"returned={len(display_items)}"
    )

    return _json_result({
        "success": True,
        "count": len(items),
        "items": display_items,
        "truncated": len(items) > len(display_items),
        "scope": {
            "userId": uid,
            "processCodes": codes,
            "days": days,
        },
    })


# ============================================================
# 工具：同意 / 拒绝审批任务
# ============================================================

@tool
def dingtalk_execute_approval_task(
    process_instance_id: str,
    task_id: int,
    result: str,
    actioner_user_id: str = "",
    remark: str = "",
    title: str = "",
) -> str:
    """同意或拒绝一条钉钉待处理审批任务。

    当用户明确要求“同意这条审批”“拒绝/驳回这条审批”
    “帮我审批通过/不通过”等时调用本工具。

    参数说明：
    - process_instance_id：审批实例 ID，从待审批列表结果中获取。
    - task_id：待处理任务 ID，从待审批列表结果中获取。
    - result：只能为 agree（同意）或 refuse（拒绝）。
    - actioner_user_id：处理人的钉钉 userId。
      留空时优先使用账号保存的钉钉身份；没有保存时使用系统默认。
    - remark：审批意见，可以为空。
    - title：审批标题，仅用于 App 弹窗展示，可不填。

    确认规则：
    - 调用本工具后，App 会弹窗展示审批标题、实例 ID、
      任务 ID、处理人、操作和审批意见；
    - 只有用户点击确认，才会真正执行同意/拒绝；
    - 用户取消或确认超时，不会执行任何操作。
    """
    process_instance_id = str(process_instance_id or "").strip()
    actioner_user_id = str(actioner_user_id or "").strip()
    remark = str(remark or "").strip()
    title = str(title or "").strip()
    result = str(result or "").strip().lower()

    # 兼容模型直接传中文
    result = {
        "同意": "agree",
        "通过": "agree",
        "批准": "agree",
        "拒绝": "refuse",
        "驳回": "refuse",
        "不同意": "refuse",
    }.get(result, result)

    if not process_instance_id:
        return _json_result({
            "success": False,
            "error": "process_instance_id 不能为空",
        })

    try:
        task_id = int(task_id)
    except (TypeError, ValueError):
        return _json_result({
            "success": False,
            "error": "task_id 必须是整数",
        })

    if result not in {"agree", "refuse"}:
        return _json_result({
            "success": False,
            "error": "result 必须是 agree 或 refuse",
        })

    if len(remark) > 1024:
        return _json_result({
            "success": False,
            "error": "审批意见不能超过 1024 个字符",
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

    uid = session.resolve_dingtalk_user_id(actioner_user_id)

    if not uid:
        return _json_result({
            "success": False,
            "need_actioner_user_id": True,
            "message": (
                "请先向用户询问处理人的钉钉 userId"
                "（不是手机号，也不是姓名）。"
            ),
        })

    if not DINGTALK_CLIENT_ID or not DINGTALK_CLIENT_SECRET:
        return _json_result({
            "success": False,
            "error": (
                "钉钉应用未配置：请检查 config.py 或 .env 中的 "
                "DINGTALK_CLIENT_ID / DINGTALK_CLIENT_SECRET。"
            ),
        })

    action_label = "同意" if result == "agree" else "拒绝"

    details = (
        f"审批标题：{title or '（未提供）'}\n"
        f"审批实例 ID：{process_instance_id}\n"
        f"任务 ID：{task_id}\n"
        f"处理人钉钉 userId：{uid}\n"
        f"操作：{action_label}\n"
        f"审批意见：{remark or '（未填写）'}"
    )

    status = session.request_client_confirmation(
        name="dingtalk_execute_approval_task",
        title="确认钉钉审批操作",
        text="即将对以下钉钉审批任务执行操作，请确认：",
        details=details,
    )

    if status != "confirmed":
        messages = {
            "cancelled": "用户取消了操作，审批未执行。",
            "timeout": "等待用户确认超时，审批未执行。",
            "unavailable": "客户端不可用，审批未执行。",
        }

        return _json_result({
            "success": False,
            "cancelled": status == "cancelled",
            "message": messages.get(
                status,
                "用户未确认，审批未执行。",
            ),
        })

    mcp_tools = _load_mcp_module()
    _prepare_env()

    try:
        data = _run_async(
            mcp_tools.dingtalk_execute_approval_task(
                process_instance_id=process_instance_id,
                task_id=task_id,
                actioner_user_id=uid,
                result=result,
                remark=remark,
                confirmed=True,
            ),
            timeout=DINGTALK_TIMEOUT + 60,
        )
    except Exception as exc:
        logger.exception(
            "钉钉审批操作失败 "
            f"process_instance_id={process_instance_id} "
            f"task_id={task_id} result={result}"
        )
        return _json_result({
            "success": False,
            "error": f"钉钉审批操作失败：{exc}",
        })

    logger.info(
        "钉钉审批操作完成 "
        f"process_instance_id={process_instance_id} "
        f"task_id={task_id} result={result} "
        f"success={data.get('success') if isinstance(data, dict) else None}"
    )

    return _json_result(data)


# ============================================================
# 工具：设置 / 清除默认钉钉身份
# ============================================================

@tool
def dingtalk_set_identity(
    user_id: str = "",
    dept_id: int = 0,
    clear: bool = False,
) -> str:
    """设置后续钉钉工具默认使用的 userId / 部门 ID，并保存到当前账号。

    当用户说“以后默认用我的钉钉 userId 是 xxx”
    “默认部门改成 yyy”“清除/解绑钉钉默认身份”时调用。

    参数说明：
    - user_id：钉钉 userId；只传该值时，保留已保存的部门。
    - dept_id：部门 ID；只传该值时，保留已保存的 userId。
    - clear：True 时清空两个值，回到引擎默认。

    本工具只修改本地保存的默认身份，不会调用钉钉接口。
    如果用户只是临时查询某个 userId 的审批，不要调用本工具，
    直接在 dingtalk_list_pending_approvals 里传 user_id。
    """
    session = current_session.get()

    if session is None:
        return _json_result({
            "success": False,
            "error": "当前工具不在用户会话上下文中。",
        })

    try:
        result = session.set_dingtalk_identity(
            user_id=user_id,
            dept_id=dept_id,
            clear=clear,
        )
    except ValueError as exc:
        return _json_result({
            "success": False,
            "error": str(exc),
        })
    except Exception as exc:
        logger.exception("设置钉钉默认身份失败")
        return _json_result({
            "success": False,
            "error": f"设置钉钉默认身份失败：{exc}",
        })

    if not result.get("persisted"):
        message = "已在本次会话生效，但保存到账号失败，请稍后重试。"
    elif clear:
        message = "钉钉默认身份已清除，后续将使用引擎默认值。"
    else:
        message = "钉钉默认身份已更新并保存到当前账号。"

    logger.info(
        "钉钉默认身份已更新 "
        f"user_id={session.user_id} "
        f"dingtalk_user_id={result.get('dingtalk_user_id')} "
        f"dingtalk_dept_id={result.get('dingtalk_dept_id')} "
        f"persisted={result.get('persisted')}"
    )

    return _json_result({
        "success": True,
        "message": message,
        **result,
    })
