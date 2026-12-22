"""App 内工单工具（供模型调用，也作为 App 工单接口的基础）。"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from langchain_core.tools import tool

from config import FILE_UPLOAD_MANIFEST_NAME
from tool_runtime import TOOL_DISPLAY_NAMES, current_session
from monitor_class.work_order import work_order_notification
from monitor_class.work_order.work_order_service import (
    WorkOrderError,
    get_work_order_service,
)


logger = logging.getLogger("agent_engine")

DISPLAY_NAMES = {
    "work_order_list_accounts": "工单负责人列表",
    "work_order_create": "创建工单",
    "work_order_list": "查询工单",
    "work_order_get": "查看工单",
    "work_order_update_status": "更新工单状态",
}

_service_override = None


def _service():
    return _service_override or get_work_order_service()


def _json(payload: dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False)


# 工具参数可以指定工单负责人，实际操作人必须从发起调用的会话中读取。
def _account_id(session: Any) -> int:
    try:
        return int(getattr(session, "account_id", 0) or 0)
    except (TypeError, ValueError):
        return 0


def _conversation_files_dir(session: Any) -> Path | None:
    store = getattr(session, "history_store", None)
    conversation_id = str(getattr(session, "conversation_id", "") or "")
    if store is None or not conversation_id:
        return None
    try:
        return Path(store.files_dir(conversation_id))
    except Exception:
        return None


def _manifest_uploads(files_dir: Path) -> list[dict[str, Any]]:
    manifest_path = files_dir / FILE_UPLOAD_MANIFEST_NAME
    if not manifest_path.is_file():
        return []
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
    except Exception:
        logger.exception("读取会话附件清单失败")
        return []
    uploads = data.get("uploads") if isinstance(data, dict) else None
    return [item for item in uploads if isinstance(item, dict)] if isinstance(uploads, list) else []


# 模型提供的是附件名，按当前会话的上传清单匹配原名或存储名，再按实际路径去重。
def _resolve_conversation_attachments(
    session: Any,
    names: list[str] | None,
) -> list[dict[str, Any]]:
    requested = [str(name).strip() for name in (names or []) if str(name).strip()]
    if not requested:
        return []
    files_dir = _conversation_files_dir(session)
    if files_dir is None or not files_dir.is_dir():
        raise WorkOrderError("当前对话没有可用的附件目录")

    uploads = _manifest_uploads(files_dir)
    resolved: list[dict[str, Any]] = []
    seen_paths: set[str] = set()

    for name in requested:
        clean_name = Path(name).name
        match: dict[str, Any] | None = None
        for item in uploads:
            if clean_name in (
                str(item.get("original_name") or ""),
                str(item.get("stored_name") or ""),
            ):
                match = item
                break
        path = files_dir / (
            str(match.get("stored_name")) if match else clean_name
        )
        if match is None and not path.is_file():
            raise WorkOrderError(f"未找到当前对话附件：{name}")
        if not path.is_file():
            raise WorkOrderError(f"附件文件不存在：{name}")
        key = str(path.resolve()).casefold()
        if key in seen_paths:
            continue
        seen_paths.add(key)
        resolved.append({
            "path": str(path),
            "original_name": str(
                (match or {}).get("original_name") or path.name
            ),
            "mime": str((match or {}).get("mime") or ""),
        })
    return resolved


@tool
def work_order_list_accounts() -> str:
    """列出可指定为工单负责人的 App 账号。

    当用户说“把工单交给某某”但不知道 App 账号 ID 时，先调用本工具
    按姓名/用户名查找负责人。
    """
    session = current_session.get()
    if session is None:
        return _json({"success": False, "error": "当前不在会话上下文中"})
    accounts = _service().list_accounts()
    return _json({"success": True, "count": len(accounts), "accounts": accounts})


@tool
def work_order_create(
    title: str,
    description: str = "",
    assignee_account_id: int = 0,
    assignee_username: str = "",
    priority: str = "一般",
    attachments: list[str] | None = None,
) -> str:
    """在 HarnessApp 中创建工单并发送给负责人。

    创建人固定为当前登录的 App 账号。负责人可以用 App 账号 ID 或用户名
    指定，二者至少提供一个。attachments 是当前对话里已上传附件的文件名，
    例如 ["合同.pdf"]；文件会被复制到工单附件目录，工单创建后通过钉钉
    工作通知提醒负责人。
    """
    session = current_session.get()
    account_id = _account_id(session)
    if session is None or account_id <= 0:
        return _json({"success": False, "error": "缺少当前 App 账号"})

    try:
        attachments_data = _resolve_conversation_attachments(
            session, attachments
        )
        order = _service().create_work_order(
            creator_account_id=account_id,
            assignee_account_id=assignee_account_id,
            assignee_username=assignee_username,
            title=title,
            description=description,
            priority=priority,
            attachments=attachments_data,
        )
    except WorkOrderError as exc:
        return _json({"success": False, "error": str(exc)})
    except Exception as exc:
        logger.exception("创建工单失败")
        return _json({"success": False, "error": f"创建工单失败：{exc}"})

    assignee = _service().find_account(order["assigneeAccountId"])
    notification = work_order_notification.send_work_order_notification(
        order, assignee
    )
    return _json({
        "success": True,
        "workOrder": order,
        "notification": notification,
    })


@tool
def work_order_list(status: str = "", limit: int = 20) -> str:
    """查询当前 App 账号可见的工单（自己创建的或分配给自己的）。"""
    session = current_session.get()
    account_id = _account_id(session)
    if session is None or account_id <= 0:
        return _json({"success": False, "error": "缺少当前 App 账号"})
    try:
        orders = _service().list_work_orders(
            account_id, status=status, limit=limit
        )
    except Exception as exc:
        logger.exception("查询工单失败")
        return _json({"success": False, "error": f"查询工单失败：{exc}"})
    return _json({"success": True, "count": len(orders), "orders": orders})


@tool
def work_order_get(work_order_id: str) -> str:
    """查看一张工单的完整信息、附件清单和处理记录。"""
    session = current_session.get()
    account_id = _account_id(session)
    if session is None or account_id <= 0:
        return _json({"success": False, "error": "缺少当前 App 账号"})
    try:
        order = _service().get_work_order_for_account(
            work_order_id, account_id
        )
    except WorkOrderError as exc:
        return _json({"success": False, "error": str(exc)})
    except Exception as exc:
        logger.exception("读取工单失败")
        return _json({"success": False, "error": f"读取工单失败：{exc}"})
    return _json({"success": True, "workOrder": order})


@tool
def work_order_update_status(
    work_order_id: str,
    status: str,
    note: str = "",
) -> str:
    """更新工单状态并记录处理说明。

    状态流转：负责人可将“待处理”改为“处理中”，再将“处理中”改为
    “已完成”；创建人可将未关闭的工单改为“已关闭”。不提供审批操作。
    """
    session = current_session.get()
    account_id = _account_id(session)
    if session is None or account_id <= 0:
        return _json({"success": False, "error": "缺少当前 App 账号"})
    try:
        order = _service().update_status(
            work_order_id,
            actor_account_id=account_id,
            new_status=status,
            note=note,
        )
    except WorkOrderError as exc:
        return _json({"success": False, "error": str(exc)})
    except Exception as exc:
        logger.exception("更新工单状态失败")
        return _json({"success": False, "error": f"更新工单状态失败：{exc}"})
    return _json({"success": True, "workOrder": order})


# 这里注册供模型调用的工单操作。跨来源只读查询 list_my_tasks 在 tools.py 单独注册。
def register_work_order_tools(registry) -> None:
    for name, display_name in DISPLAY_NAMES.items():
        TOOL_DISPLAY_NAMES.setdefault(name, display_name)

    for tool_object in (
        work_order_list_accounts,
        work_order_create,
        work_order_list,
        work_order_get,
        work_order_update_status,
    ):
        if tool_object.name not in registry.names():
            registry.register(tool_object, executor="local")
