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
import re
import threading
from pathlib import Path
from typing import Any

from langchain_core.tools import tool

from config import (
    DINGTALK_CLIENT_ID,
    DINGTALK_CLIENT_SECRET,
    DINGTALK_FORM_EXPORT_DIR,
    DINGTALK_ORIGINATOR_USER_ID,
    DINGTALK_PENDING_DAYS,
    DINGTALK_QUERY_TIMEOUT,
    DINGTALK_TIMEOUT,
)
from tool_runtime import current_session, emit_tool_progress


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


def _compact_schema_controls(controls) -> list[dict]:
    """精简表单 schema 控件，避免完整选项/原始字段撑大上下文。"""
    if not isinstance(controls, list):
        return []

    compact: list[dict] = []

    for control in controls:
        if not isinstance(control, dict):
            continue

        options = control.get("options") or []
        if not isinstance(options, list):
            options = []

        item: dict = {
            "componentName": control.get("componentName") or "",
            "id": control.get("id") or "",
            "label": control.get("label") or "",
            "bizAlias": control.get("bizAlias") or "",
            "bizType": control.get("bizType") or "",
            "required": bool(control.get("required")),
            "placeholder": control.get("placeholder") or "",
            "options": options[:30],
            "unit": control.get("unit") or "",
            "format": control.get("format") or "",
            "align": control.get("align") or "",
            "tableViewMode": control.get("tableViewMode") or "",
        }

        if len(options) > 30:
            item["optionsTruncated"] = True

        if control.get("text"):
            item["text"] = control["text"]

        children = control.get("children")
        if isinstance(children, list) and children:
            item["children"] = _compact_schema_controls(children)

        compact.append(item)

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

    emit_tool_progress("等待 App 确认提交钉钉审批…")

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

    emit_tool_progress("正在提交钉钉审批…")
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

    emit_tool_progress("钉钉审批已提交")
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

    emit_tool_progress("正在查询钉钉待审批…")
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

    emit_tool_progress(
        f"查询完成，共 {len(items)} 条待审批"
    )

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

    emit_tool_progress("等待 App 确认审批操作…")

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

    emit_tool_progress("正在执行钉钉审批操作…")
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

    emit_tool_progress("钉钉审批操作完成")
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

    emit_tool_progress("正在保存钉钉默认身份…")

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

    emit_tool_progress("钉钉默认身份已更新")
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


# ============================================================
# 工具：按姓名搜索钉钉用户
# ============================================================

@tool
def dingtalk_search_user_by_name(
    query_word: str,
    offset: int = 0,
    size: int = 20,
    full_match_field: int = 1,
) -> str:
    """按姓名、拼音或英文名搜索钉钉用户，返回匹配的 userId 列表。

    当用户只提供姓名、不知道钉钉 userId，或说“查一下刘博的待审批”
    “以后用刘博的钉钉身份”等时，先调用本工具。

    参数说明：
    - query_word：搜索关键词，通常是姓名。
    - offset：分页页码，从 0 开始，默认 0。
    - size：分页大小，范围 1-100，默认 20。
    - full_match_field：1 精确匹配姓名，0 模糊匹配，默认 1。
      精确匹配不到时可以改用 0 再试一次。

    返回：
    - success、queryWord、count、userIds、hasMore、totalCount。
    - 结果只有 userId；需要姓名和部门时，再对每个 userId 调用
      dingtalk_get_user_detail。
    """
    query_word = str(query_word or "").strip()

    if not query_word:
        return _json_result({
            "success": False,
            "need_query_word": True,
            "message": "请先向用户询问要搜索的姓名。",
        })

    try:
        offset = int(offset)
        size = int(size)
        full_match_field = int(full_match_field)
    except (TypeError, ValueError):
        return _json_result({
            "success": False,
            "error": (
                "offset / size / full_match_field 必须是整数"
            ),
        })

    if offset < 0:
        return _json_result({
            "success": False,
            "error": "offset 不能小于 0",
        })

    if not 1 <= size <= 100:
        return _json_result({
            "success": False,
            "error": "size 必须在 1 到 100 之间",
        })

    if full_match_field not in (0, 1):
        return _json_result({
            "success": False,
            "error": "full_match_field 只能为 0 或 1",
        })

    if not DINGTALK_CLIENT_ID or not DINGTALK_CLIENT_SECRET:
        return _json_result({
            "success": False,
            "error": (
                "钉钉应用未配置：请检查 config.py 或 .env 中的 "
                "DINGTALK_CLIENT_ID / DINGTALK_CLIENT_SECRET。"
            ),
        })

    emit_tool_progress("正在搜索钉钉用户…")
    _prepare_env()
    mcp_tools = _load_mcp_module()

    try:
        result = _run_async(
            mcp_tools.dingtalk_search_user_by_name(
                query_word=query_word,
                offset=offset,
                size=size,
                full_match_field=full_match_field,
            ),
            timeout=DINGTALK_TIMEOUT + 60,
        )
    except Exception as exc:
        logger.exception(
            "钉钉用户搜索失败 "
            f"query_word={query_word!r}"
        )
        return _json_result({
            "success": False,
            "error": f"钉钉用户搜索失败：{exc}",
        })

    user_ids = result.get("userIds") if isinstance(result, dict) else None

    if not isinstance(user_ids, list):
        user_ids = []

    user_ids = [
        str(uid).strip()
        for uid in user_ids
        if str(uid).strip()
    ]

    emit_tool_progress(
        f"搜索完成，共 {len(user_ids)} 个用户"
    )
    logger.info(
        "钉钉用户搜索成功 "
        f"query_word={query_word!r} "
        f"count={len(user_ids)}"
    )

    return _json_result({
        "success": True,
        "queryWord": (
            result.get("queryWord")
            if isinstance(result, dict)
            else query_word
        ) or query_word,
        "count": len(user_ids),
        "userIds": user_ids,
        "hasMore": bool(
            result.get("hasMore")
            if isinstance(result, dict)
            else False
        ),
        "totalCount": (
            result.get("totalCount")
            if isinstance(result, dict)
            else None
        ),
    })


# ============================================================
# 工具：查询钉钉用户详情（姓名 / 部门）
# ============================================================

@tool
def dingtalk_get_user_detail(
    user_id: str,
    language: str = "zh_CN",
) -> str:
    """根据钉钉 userId 查询用户姓名和所在部门 ID 列表。

    当已经拿到 userId，需要确认姓名或获取部门 ID 时调用。
    典型场景：
    - 按姓名搜索到多个 userId，逐个查询详情让用户确认；
    - 用户说“以后默认用我的钉钉身份”时，查部门 ID 后
      再调用 dingtalk_set_identity 保存；
    - 按姓名查询待审批或提交审批前，先解析 userId + 部门。

    参数说明：
    - user_id：钉钉 userId（不是姓名或手机号）。
      可先调用 dingtalk_search_user_by_name 获取。
    - language：通讯录语言，zh_CN（默认）或 en_US。

    返回：
    - success、userId、name、departmentIds。
    """
    user_id = str(user_id or "").strip()
    language = str(language or "zh_CN").strip()

    if not user_id:
        return _json_result({
            "success": False,
            "need_user_id": True,
            "message": "请先提供钉钉 userId。",
        })

    if language not in ("zh_CN", "en_US"):
        return _json_result({
            "success": False,
            "error": "language 只能为 zh_CN 或 en_US",
        })

    if not DINGTALK_CLIENT_ID or not DINGTALK_CLIENT_SECRET:
        return _json_result({
            "success": False,
            "error": (
                "钉钉应用未配置：请检查 config.py 或 .env 中的 "
                "DINGTALK_CLIENT_ID / DINGTALK_CLIENT_SECRET。"
            ),
        })

    emit_tool_progress("正在查询钉钉用户详情…")
    _prepare_env()
    mcp_tools = _load_mcp_module()

    try:
        result = _run_async(
            mcp_tools.dingtalk_get_user_detail(
                user_id=user_id,
                language=language,
            ),
            timeout=DINGTALK_TIMEOUT + 60,
        )
    except Exception as exc:
        logger.exception(
            "查询钉钉用户详情失败 "
            f"user_id={user_id}"
        )
        return _json_result({
            "success": False,
            "error": f"查询钉钉用户详情失败：{exc}",
        })

    if not isinstance(result, dict):
        return _json_result({
            "success": False,
            "error": "钉钉用户详情返回格式异常",
        })

    department_ids = result.get("departmentIds") or []

    if not isinstance(department_ids, list):
        department_ids = []

    emit_tool_progress("钉钉用户详情已获取")
    logger.info(
        "钉钉用户详情查询成功 "
        f"user_id={user_id} "
        f"department_count={len(department_ids)}"
    )

    # 不把 raw（可能含手机号等）回传给模型
    return _json_result({
        "success": True,
        "userId": result.get("userId") or user_id,
        "name": result.get("name") or "",
        "departmentIds": department_ids,
    })


# ============================================================
# 工具：查询用户可见的审批模板
# ============================================================

@tool
def dingtalk_list_user_visible_approval_templates(
    user_id: str = "",
    max_results: int = 100,
    next_token: int = 0,
    display_limit: int = 30,
) -> str:
    """查询指定钉钉用户可见的全部审批模板。

    当用户问“我有哪些审批模板”“企业有哪些审批表单”
    “查一下这个账号可用的审批模板”等时调用。

    参数说明：
    - user_id：钉钉 userId。留空时查询企业全部模板；
      要查询某个用户的可见模板时，传该用户的钉钉 userId。
    - max_results：每页数量，范围 1-100，默认 100。
    - next_token：起始分页游标，默认 0；工具会自动翻页取完。
    - display_limit：最多返回多少条给模型展示，默认 30；
      工具仍会查询全部模板，count 是总数，超过时 truncated=true，
      并在 message 中说明“共多少条、当前展示前多少条”。

    返回：
    success、userId、count、items、truncated、message、pageCount、scope。
    """
    user_id = str(user_id or "").strip()

    try:
        max_results = int(max_results)
        next_token = int(next_token)
        display_limit = int(display_limit)
    except (TypeError, ValueError):
        return _json_result({
            "success": False,
            "error": (
                "max_results / next_token / display_limit "
                "必须是整数"
            ),
        })

    if not 1 <= max_results <= 100:
        return _json_result({
            "success": False,
            "error": "max_results 必须在 1 到 100 之间",
        })

    if next_token < 0:
        return _json_result({
            "success": False,
            "error": "next_token 不能小于 0",
        })

    if not 1 <= display_limit <= 100:
        return _json_result({
            "success": False,
            "error": "display_limit 必须在 1 到 100 之间",
        })

    if not DINGTALK_CLIENT_ID or not DINGTALK_CLIENT_SECRET:
        return _json_result({
            "success": False,
            "error": (
                "钉钉应用未配置：请检查 config.py 或 .env 中的 "
                "DINGTALK_CLIENT_ID / DINGTALK_CLIENT_SECRET。"
            ),
        })

    emit_tool_progress("正在查询钉钉审批模板…")
    _prepare_env()
    mcp_tools = _load_mcp_module()

    try:
        result = _run_async(
            mcp_tools.dingtalk_list_user_visible_approval_templates(
                user_id=user_id,
                max_results=max_results,
                next_token=next_token,
                include_raw=False,
            ),
            timeout=DINGTALK_QUERY_TIMEOUT,
        )
    except Exception as exc:
        logger.exception(
            "查询钉钉审批模板失败 "
            f"user_id={user_id or '企业全部'}"
        )
        return _json_result({
            "success": False,
            "error": f"查询钉钉审批模板失败：{exc}",
        })

    items = result.get("items") if isinstance(result, dict) else None

    if not isinstance(items, list):
        items = []

    display_items: list[dict] = []

    for item in items[:display_limit]:
        if not isinstance(item, dict):
            continue

        display_items.append({
            "name": item.get("name") or "",
            "processCode": item.get("processCode") or "",
            "dirName": item.get("dirName") or "",
            "url": item.get("url") or "",
        })

    total = len(items)
    truncated = total > len(display_items)

    emit_tool_progress(
        f"查询完成，共 {total} 个审批模板"
    )

    if truncated:
        message = (
            f"共 {total} 个审批模板，"
            f"这里展示前 {len(display_items)} 个。"
        )
    else:
        message = f"共 {total} 个审批模板。"

    logger.info(
        "钉钉审批模板查询成功 "
        f"user_id={user_id or '企业全部'} "
        f"count={total} displayed={len(display_items)}"
    )

    return _json_result({
        "success": True,
        "userId": (
            result.get("userId")
            if isinstance(result, dict)
            else None
        ) or (user_id or None),
        "count": total,
        "items": display_items,
        "truncated": truncated,
        "message": message,
        "pageCount": (
            result.get("pageCount")
            if isinstance(result, dict)
            else None
        ),
        "scope": (
            result.get("scope")
            if isinstance(result, dict)
            else None
        ) or {
            "userId": user_id or None,
            "maxResults": max_results,
            "startNextToken": next_token,
        },
    })


# ============================================================
# 工具：查询审批表单详细 schema
# ============================================================

@tool
def dingtalk_get_approval_form_schema(
    process_code: str,
    detail_mode: str = "compact",
    save: bool = False,
    save_dir: str = "",
) -> str:
    """根据 processCode 获取钉钉审批表单的 schema。

    当用户说“看看这个审批表单的字段/样式”
    “MCP联调测试一的表单结构是什么”等时调用。
    只接受 processCode；如果不知道，先调用
    dingtalk_list_user_visible_approval_templates 查模板列表。

    参数说明：
    - process_code：审批模板 processCode，通常以 PROC- 开头。
    - detail_mode：
        "compact"（默认）：精简模式，只保留关键控件字段；
        "full"：完整详细模式，包含更多字段和 raw 原始数据。
    - save：是否把表单 schema 保存到引擎侧指定目录；
      用户在对话里明确说“保存/不保存”时使用。
      保存的是本次获取到的 schema；需要包含 raw 原始字段时，
      请同时设置 detail_mode="full"。
    - save_dir：保存目录；留空时使用 config.py 的
      DINGTALK_FORM_EXPORT_DIR。相对路径会拼到该目录下。

    返回：
    success、processCode、name、memo、status、controlCount、controls；
    detail_mode="full" 时还包含完整字段和 raw；
    save=true 时返回 saved、savedPath；保存失败时返回 saveError。
    """
    process_code = str(process_code or "").strip()
    detail_mode = str(detail_mode or "compact").strip().lower()
    save_dir = str(save_dir or "").strip()

    if not process_code:
        return _json_result({
            "success": False,
            "error": "process_code 不能为空",
        })

    if detail_mode not in ("compact", "full"):
        return _json_result({
            "success": False,
            "error": "detail_mode 只能为 compact 或 full",
        })

    if not DINGTALK_CLIENT_ID or not DINGTALK_CLIENT_SECRET:
        return _json_result({
            "success": False,
            "error": (
                "钉钉应用未配置：请检查 config.py 或 .env 中的 "
                "DINGTALK_CLIENT_ID / DINGTALK_CLIENT_SECRET。"
            ),
        })

    emit_tool_progress("正在获取钉钉表单结构…")
    _prepare_env()
    mcp_tools = _load_mcp_module()

    try:
        result = _run_async(
            mcp_tools.dingtalk_get_approval_form_schema(
                process_code=process_code,
                include_raw=(detail_mode == "full"),
            ),
            timeout=DINGTALK_TIMEOUT + 60,
        )
    except Exception as exc:
        logger.exception(
            "查询钉钉审批表单 schema 失败 "
            f"process_code={process_code}"
        )
        return _json_result({
            "success": False,
            "error": f"查询钉钉审批表单 schema 失败：{exc}",
        })

    if not isinstance(result, dict):
        return _json_result({
            "success": False,
            "error": "钉钉审批表单 schema 返回格式异常",
        })

    saved = False
    saved_path = ""
    save_error = ""

    if save:
        try:
            if save_dir:
                target_dir = Path(save_dir).expanduser()
                if not target_dir.is_absolute():
                    target_dir = DINGTALK_FORM_EXPORT_DIR / target_dir
            else:
                target_dir = DINGTALK_FORM_EXPORT_DIR

            target_dir.mkdir(parents=True, exist_ok=True)

            safe_code = re.sub(
                r"[^0-9A-Za-z_.-]",
                "_",
                process_code,
            ).strip("._") or "form"

            file_path = target_dir / f"{safe_code}.json"
            file_path.write_text(
                json.dumps(
                    result,
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )

            saved = True
            saved_path = str(file_path)
        except Exception as exc:
            logger.exception(
                "保存钉钉审批表单 schema 失败 "
                f"process_code={process_code} "
                f"save_dir={save_dir or DINGTALK_FORM_EXPORT_DIR}"
            )
            save_error = str(exc)

    if detail_mode == "compact":
        controls = _compact_schema_controls(
            result.get("controls") or []
        )

        payload: dict = {
            "success": True,
            "processCode": result.get("processCode") or process_code,
            "name": result.get("name") or "",
            "memo": result.get("memo") or "",
            "status": result.get("status") or "",
            "formCode": result.get("formCode") or "",
            "formUuid": result.get("formUuid") or "",
            "schemaTitle": result.get("schemaTitle") or "",
            "controlCount": result.get("controlCount") or len(controls),
            "controls": controls,
        }
    else:
        payload = {"success": True, **result}

    payload["detailMode"] = detail_mode

    if save:
        payload["saved"] = saved
        payload["savedPath"] = saved_path

        if save_error:
            payload["saveError"] = save_error

    emit_tool_progress(
        "钉钉表单结构已获取"
        + ("并已保存" if saved else "")
    )

    logger.info(
        "钉钉审批表单 schema 查询成功 "
        f"process_code={process_code} "
        f"detail_mode={detail_mode} "
        f"saved={saved}"
    )

    return _json_result(payload)


# ============================================================
# 工具：通用表单查询
# ============================================================

@tool
def dingtalk_find_approval_form_by_name(
    form_name: str,
    exact_match: bool = False,
    user_id: str = "",
    max_results: int = 100,
) -> str:
    """按名称查找钉钉审批表单，返回 schema 和提交能力。

    用户要提交某个审批表单时，先调用本工具。
    - user_id 留空时查询企业全部表单。
    - 返回 submissionSupport.autoSubmit=true 时，才能调用
      dingtalk_submit_general_form。
    - autoSubmit=false 时不要尝试提交，向用户说明
      suiteTypes、reasons 和 clientUrl。
    - schema.controls 中提供字段 label、类型、是否必填、选项；
      form_values 的 key 优先使用 label，也兼容 id/bizAlias。
    """
    form_name = str(form_name or "").strip()

    if not form_name:
        return _json_result({
            "success": False,
            "error": "form_name 不能为空",
        })

    if not DINGTALK_CLIENT_ID or not DINGTALK_CLIENT_SECRET:
        return _json_result({
            "success": False,
            "error": (
                "钉钉应用未配置：请检查 config.py 或 .env 中的 "
                "DINGTALK_CLIENT_ID / DINGTALK_CLIENT_SECRET。"
            ),
        })

    emit_tool_progress("正在查询钉钉审批模板…")
    _prepare_env()
    mcp_tools = _load_mcp_module()

    try:
        result = _run_async(
            mcp_tools.dingtalk_find_approval_form_by_name(
                form_name=form_name,
                exact_match=exact_match,
                user_id=user_id,
                max_results=max_results,
                include_raw=False,
            ),
            timeout=DINGTALK_QUERY_TIMEOUT,
        )
    except Exception as exc:
        logger.exception(
            f"查询钉钉通用表单失败 form_name={form_name!r}"
        )
        return _json_result({
            "success": False,
            "error": f"查询钉钉表单失败：{exc}",
        })

    for form in result.get("forms") or []:
        schema = form.get("schema")
        if isinstance(schema, dict):
            schema["controls"] = _compact_schema_controls(
                schema.get("controls") or []
            )

    result["userMessage"] = _build_general_form_find_message(result)
    emit_tool_progress("钉钉表单查询完成")
    return _json_result(result)


# ============================================================
# 工具：提交通用表单
# ============================================================

@tool
def dingtalk_submit_general_form(
    form_name: str,
    process_code: str,
    form_values: dict | None = None,
    target_select_actioners: list[dict] | None = None,
    originator_user_id: str = "",
    dept_id: int = 0,
) -> str:
    """提交钉钉通用审批表单。

    使用流程：
    1. 先用 dingtalk_find_approval_form_by_name 查表单；
    2. 按 schema.controls[].label 组装 form_values；缺少必填字段时
       先向用户询问，不要编造值；
    3. 附件字段（DDAttachment）可以直接把钉钉附件对象放进 form_values，
       例如 [{"spaceId": "...", "fileName": "...", "fileSize": "...",
       "fileType": "...", "fileId": "..."}]；
       也可以写 ["@attach:会话附件文件名"]，Agent 会先把本地文件
       上传到钉钉审批钉盘，再替换成附件对象；
    4. 图片字段（DDPhotoField）可以使用公网 URL、media_id，
       或 ["@file:会话附件文件名"]，Agent 会先上传到钉钉 media；
    5. stage=need_approvers 时向用户索要审批人/抄送人 userId，
       再带 target_select_actioners 重新调用，格式：
       [{"actionerKey": "manual_sid-...",
         "actionerUserIds": ["userId1", "userId2"]}]；
    6. 预检通过后 App 会弹窗确认，用户取消则不会提交。
    """
    form_name = str(form_name or "").strip()
    process_code = str(process_code or "").strip()

    if not process_code:
        return _json_result({
            "success": False,
            "error": "process_code 不能为空",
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
            "error": "当前工具不在用户会话上下文中。",
        })

    uid = session.resolve_dingtalk_user_id(originator_user_id)

    if not uid:
        return _json_result({
            "success": False,
            "need_originator_user_id": True,
            "message": (
                "请先向用户询问发起人的钉钉 userId"
                "（不是手机号，也不是姓名）。"
            ),
        })

    dept = session.resolve_dingtalk_dept_id(dept_id)

    if dept <= 0:
        return _json_result({
            "success": False,
            "need_dept_id": True,
            "message": "请先向用户询问发起人的钉钉部门 ID。",
        })

    values = dict(form_values or {})

    if not isinstance(values, dict):
        return _json_result({
            "success": False,
            "error": "form_values 必须是对象",
        })

    _prepare_env()
    mcp_tools = _load_mcp_module()

    uploaded_files: dict[str, str] = {}
    uploaded_attachments: dict[str, dict] = {}

    emit_tool_progress("正在处理表单附件…")

    try:
        values = _replace_general_form_file_markers(
            session=session,
            user_id=uid,
            value=values,
            mcp_tools=mcp_tools,
            uploaded=uploaded_files,
            attachments=uploaded_attachments,
        )
    except Exception as exc:
        logger.exception("通用表单附件上传失败")
        return _json_result({
            "success": False,
            "error": f"附件上传失败：{exc}",
        })

    emit_tool_progress("正在预检钉钉表单…")

    try:
        precheck = _run_async(
            mcp_tools.dingtalk_submit_general_form(
                form_name=form_name,
                process_code=process_code,
                originator_user_id=uid,
                dept_id=dept,
                form_values=values,
                schema=None,
                auto_fill_missing=False,
                confirmed=False,
                target_select_actioners=target_select_actioners,
            ),
            timeout=DINGTALK_QUERY_TIMEOUT,
        )
    except Exception as exc:
        logger.exception(
            f"钉钉通用表单预检失败 form_name={form_name!r}"
        )
        return _json_result({
            "success": False,
            "error": f"表单预检失败：{exc}",
        })

    if isinstance(precheck.get("formComponentValues"), list):
        precheck["formComponentValues"] = _compact_form_values(
            precheck["formComponentValues"]
        )

    if precheck.get("stage") != "confirm":
        precheck["userMessage"] = _build_general_form_submit_message(
            precheck
        )
        return _json_result(precheck)

    details = _format_general_form_confirmation(
        precheck,
        uid,
        dept,
        uploaded_files,
        uploaded_attachments,
    )

    emit_tool_progress("等待 App 确认提交钉钉表单…")

    status = session.request_client_confirmation(
        name="dingtalk_submit_general_form",
        title="确认提交钉钉表单",
        text=f"即将提交钉钉表单「{form_name}」，请确认以下信息：",
        details=details,
    )

    if status != "confirmed":
        messages = {
            "cancelled": "用户取消了提交，表单未提交。",
            "timeout": "等待用户确认超时，表单未提交。",
            "unavailable": "客户端不可用，表单未提交。",
        }

        return _json_result({
            "success": False,
            "submitted": False,
            "cancelled": status == "cancelled",
            "formName": form_name,
            "processCode": process_code,
            "message": messages.get(
                status,
                "用户未确认，表单未提交。",
            ),
        })

    emit_tool_progress("正在提交钉钉表单…")

    try:
        final = _run_async(
            mcp_tools.dingtalk_submit_general_form(
                form_name=form_name,
                process_code=process_code,
                originator_user_id=uid,
                dept_id=dept,
                form_values=values,
                schema=None,
                auto_fill_missing=False,
                confirmed=True,
                target_select_actioners=target_select_actioners,
            ),
            timeout=DINGTALK_QUERY_TIMEOUT,
        )
    except Exception as exc:
        logger.exception(
            f"钉钉通用表单提交失败 form_name={form_name!r}"
        )
        return _json_result({
            "success": False,
            "submitted": False,
            "formName": form_name,
            "processCode": process_code,
            "error": f"表单提交失败：{exc}",
        })

    if isinstance(final.get("formComponentValues"), list):
        final["formComponentValues"] = _compact_form_values(
            final["formComponentValues"]
        )

    final["userMessage"] = _build_general_form_submit_message(final)

    logger.info(
        "钉钉通用表单提交完成 "
        f"form_name={form_name!r} "
        f"process_code={process_code} "
        f"submitted={final.get('submitted')} "
        f"stage={final.get('stage')} "
        f"instanceId={final.get('instanceId')}"
    )

    return _json_result(final)


# ============================================================
# 通用表单辅助函数
# ============================================================

def _build_general_form_find_message(result: dict) -> str:
    if not result.get("found"):
        return str(result.get("message") or "未找到匹配的表单")

    forms = result.get("forms") or []

    if not forms:
        return str(result.get("message") or "未找到匹配的表单")

    if len(forms) > 1:
        names = "、".join(
            str(form.get("name") or "")
            for form in forms[:10]
        )
        return (
            f"找到 {len(forms)} 个匹配表单：{names}。"
            "请让用户确认具体是哪一个。"
        )

    form = forms[0]
    support = form.get("submissionSupport") or {}

    if support.get("autoSubmit"):
        message = f"已找到表单「{form.get('name')}」，可以填写并提交。"

        hints = support.get("valueHints") or []
        if hints:
            hint_text = "、".join(
                str(item.get("control") or "")
                for item in hints
                if item.get("control")
            )
            if hint_text:
                message += f" 需要额外提供值的控件：{hint_text}。"

        return message

    suite_types = "、".join(support.get("suiteTypes") or [])
    reasons = "；".join(
        str(item.get("reason") or "")
        for item in (support.get("reasons") or [])
        if item.get("reason")
    )
    client_url = support.get("clientUrl") or form.get("url") or ""

    message = (
        f"表单「{form.get('name')}」不能通过通用接口自动提交。"
    )

    if suite_types:
        message += f" 套件类型：{suite_types}。"

    if reasons:
        message += f" 原因：{reasons}"

    if client_url:
        message += f" 请在钉钉客户端打开：{client_url}"

    return message


def _build_general_form_submit_message(result: dict) -> str:
    if result.get("submitted"):
        return f"表单已提交，实例 ID：{result.get('instanceId')}"

    stage = result.get("stage")

    if stage == "unsupported_suite":
        suite_types = "、".join(result.get("suiteTypes") or [])
        reasons = "；".join(
            str(item.get("reason") or "")
            for item in (result.get("reasons") or [])
            if item.get("reason")
        )
        client_url = result.get("clientUrl") or ""
        message = (
            f"该表单不能通过通用接口自动提交。套件类型：{suite_types}。"
            f"原因：{reasons}。"
        )
        if client_url:
            message += f"请在钉钉客户端打开：{client_url}"
        return message

    if stage == "precheck":
        reasons = "；".join(
            f"{item.get('control') or ''}：{item.get('reason') or ''}"
            for item in (result.get("reasons") or [])
        )
        message = f"表单预检未通过：{reasons}"

        hints = result.get("valueHints") or []
        if hints:
            hint_text = "；".join(
                f"{item.get('control') or ''}：{item.get('hint') or ''}"
                for item in hints
                if item.get("hint")
            )
            if hint_text:
                message += f"。补充提示：{hint_text}"

        return message

    if stage == "need_approvers":
        nodes = result.get("targetSelectNodes") or []
        names = "、".join(
            str(
                node.get("activityName")
                or node.get("activityId")
                or "审批节点"
            )
            for node in nodes
        )
        return (
            f"该表单还需要选择审批人/抄送人：{names}。"
            "请向用户索要 userId，再带 target_select_actioners 重试。"
        )

    if stage in ("forecast_api", "api"):
        return (
            f"提交失败："
            f"{result.get('reason') or result.get('message') or ''}"
        )

    return str(result.get("message") or "表单处理完成")


def _format_general_form_confirmation(
    result: dict,
    uid: str,
    dept: int,
    uploaded: dict[str, str],
    attachments: dict[str, dict],
) -> str:
    lines = [
        f"表单：{result.get('formName') or ''}",
        f"processCode：{result.get('processCode') or ''}",
        f"发起人：{uid}",
        f"部门 ID：{dept}",
        "字段：",
    ]

    values = result.get("formComponentValues") or []

    for item in values[:20]:
        name = str(item.get("name") or "")
        value = str(item.get("value") or "")

        if len(value) > 200:
            value = value[:200] + "…"

        lines.append(f"  {name}：{value}")

    if len(values) > 20:
        lines.append(f"  … 另有 {len(values) - 20} 个字段")

    skipped = result.get("skippedControls") or []

    if skipped:
        lines.append("将跳过：")
        for item in skipped[:10]:
            lines.append(
                f"  {item.get('control') or ''}"
                f"（{item.get('componentName') or ''}）"
            )

    if uploaded:
        lines.append("图片：")
        for name, media_id in uploaded.items():
            lines.append(f"  {name} -> media_id={media_id}")

    if attachments:
        lines.append("附件：")
        for name, item in attachments.items():
            lines.append(
                f"  {name} -> fileId={item.get('fileId')}"
            )

    return "\n".join(lines)


def _resolve_session_attachment(session, file_name: str) -> Path:
    store = session.history_store

    if store is None or not session.conversation_id:
        raise RuntimeError("当前会话没有附件目录")

    files_dir = store.files_dir(session.conversation_id)
    safe_name = Path(str(file_name or "")).name
    path = (files_dir / safe_name).resolve()

    if path.parent != files_dir.resolve():
        raise RuntimeError("非法的附件路径")

    if not path.is_file():
        raise RuntimeError(f"附件不存在：{safe_name}")

    return path


def _replace_general_form_file_markers(
    session,
    user_id: str,
    value,
    mcp_tools,
    uploaded: dict[str, str],
    attachments: dict[str, dict],
):
    if isinstance(value, str) and value.startswith("@attach:"):
        name = value[len("@attach:"):].strip()
        path = _resolve_session_attachment(session, name)
        attachment = _run_async(
            mcp_tools.upload_approval_attachment(
                user_id,
                str(path),
            ),
            timeout=DINGTALK_QUERY_TIMEOUT,
        )
        attachments[name] = attachment
        return attachment

    if isinstance(value, str) and value.startswith("@file:"):
        name = value[len("@file:"):].strip()
        path = _resolve_session_attachment(session, name)
        media_id = _run_async(
            mcp_tools.upload_local_image(str(path)),
            timeout=DINGTALK_TIMEOUT + 60,
        )
        uploaded[name] = media_id
        return media_id

    if isinstance(value, list):
        return [
            _replace_general_form_file_markers(
                session,
                user_id,
                item,
                mcp_tools,
                uploaded,
                attachments,
            )
            for item in value
        ]

    if isinstance(value, dict):
        return {
            key: _replace_general_form_file_markers(
                session,
                user_id,
                item,
                mcp_tools,
                uploaded,
                attachments,
            )
            for key, item in value.items()
        }

    return value
