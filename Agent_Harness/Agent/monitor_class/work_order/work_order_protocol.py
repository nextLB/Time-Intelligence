"""HarnessApp ↔ Agent 引擎的工单协议处理。

Engine 只负责把 ``work_order_*`` 请求转到这里；业务逻辑都在
WorkOrderService 中，避免把工单查询/状态转换塞进 AgentEngine 类。
"""

from __future__ import annotations

import base64
import binascii
import logging
import shutil
import tempfile
from pathlib import Path
from typing import Any, Callable

from monitor_class.work_order import work_order_notification
from monitor_class.work_order.work_order_service import (
    WorkOrderError,
    get_work_order_service,
)


logger = logging.getLogger("agent_engine")

WORK_ORDER_REQUEST_TYPES = frozenset({
    "work_order_accounts",
    "work_order_list",
    "work_order_get",
    "work_order_create",
    "work_order_update_status",
    "work_order_download_attachment",
})

# 单次内嵌传输的大小上限（MVP）。后续改成分块上传后可提高。
MAX_ATTACHMENT_BYTES = 20 * 1024 * 1024


def _account_id(account: dict[str, Any] | None) -> int:
    try:
        return int((account or {}).get("account_id") or 0)
    except (TypeError, ValueError):
        return 0


def _error(send: Callable[[dict], Any], request_type: str, message: str) -> None:
    send({
        "type": "work_order_error",
        "request_type": request_type,
        "success": False,
        "message": message,
    })


# 客户端内嵌传输的大小限制按单个附件解码后的字节数计算，与模型引用会话附件的入口不同。
def _decode_attachments(
    items: Any,
    temp_dir: Path,
) -> list[dict[str, Any]]:
    """把 App 传来的 base64 附件写进临时文件，供服务层复制。"""
    output: list[dict[str, Any]] = []
    if not isinstance(items, list):
        raise WorkOrderError("附件必须是一个数组")

    for index, item in enumerate(items):
        if not isinstance(item, dict):
            raise WorkOrderError("附件格式不正确")
        name = str(item.get("name") or "").strip()
        raw_b64 = item.get("dataBase64") or ""

        if not name or not isinstance(raw_b64, str) or not raw_b64:
            raise WorkOrderError("附件缺少文件名或内容")
        safe_name = Path(name).name
        if not safe_name:
            raise WorkOrderError("附件文件名不正确")
        try:
            raw = base64.b64decode(raw_b64, validate=True)
        except (ValueError, binascii.Error) as exc:
            raise WorkOrderError(f"附件 Base64 解码失败：{safe_name}") from exc
        if len(raw) > MAX_ATTACHMENT_BYTES:
            raise WorkOrderError(
                f"附件过大：{safe_name}（单文件上限 20MB）"
            )
        path = temp_dir / f"{index}_{safe_name}"
        path.write_bytes(raw)
        output.append({
            "path": str(path),
            "original_name": safe_name,
            "mime": str(item.get("mime") or ""),
        })
    return output


# 引擎将请求和已登录账号分别传入。这里负责协议转换与响应，具体状态变更由工单服务校验。
def handle_work_order_request(
    request: dict[str, Any],
    *,
    account: dict[str, Any] | None,
    send: Callable[[dict], Any],
) -> None:
    """处理一条工单请求；永远向 send 回一个响应。"""
    request_type = str(request.get("type") or "")
    # 操作者取自引擎传入的登录账号，不能以客户端请求中的负责人代替。
    account_id = _account_id(account)

    if account_id <= 0:
        _error(send, request_type, "请先登录 App 账号")
        return

    service = get_work_order_service()

    try:
        if request_type == "work_order_accounts":
            accounts = service.list_accounts()
            send({
                "type": "work_order_accounts_result",
                "success": True,
                "accounts": accounts,
            })
            return

        if request_type == "work_order_list":
            orders = service.list_work_orders(
                account_id,
                status=str(request.get("status") or ""),
                limit=int(request.get("limit") or 20),
            )
            send({
                "type": "work_order_list_result",
                "success": True,
                "count": len(orders),
                "orders": orders,
            })
            return

        if request_type == "work_order_get":
            order = service.get_work_order_for_account(
                str(request.get("work_order_id") or ""),
                account_id,
            )
            send({
                "type": "work_order_detail_result",
                "success": True,
                "workOrder": order,
            })
            return

        if request_type == "work_order_update_status":
            order = service.update_status(
                str(request.get("work_order_id") or ""),
                actor_account_id=account_id,
                new_status=str(request.get("status") or ""),
                note=str(request.get("note") or ""),
            )
            send({
                "type": "work_order_updated",
                "success": True,
                "workOrder": order,
            })
            return

        if request_type == "work_order_download_attachment":
            work_order_id = str(request.get("work_order_id") or "")
            attachment_id = str(request.get("attachment_id") or "")
            order = service.get_work_order_for_account(
                work_order_id, account_id
            )
            attachment = next(
                (
                    item
                    for item in order.get("attachments") or []
                    if item.get("attachmentId") == attachment_id
                ),
                None,
            )
            if attachment is None:
                raise WorkOrderError("附件不存在")
            path = service.resolve_attachment_path(
                work_order_id, attachment_id
            )
            raw = path.read_bytes()
            send({
                "type": "work_order_attachment_result",
                "success": True,
                "workOrderId": work_order_id,
                "attachmentId": attachment_id,
                "name": str(attachment.get("name") or path.name),
                "mime": str(attachment.get("mime") or ""),
                "size": len(raw),
                "dataBase64": base64.b64encode(raw).decode("ascii"),
            })
            return

        if request_type == "work_order_create":
            temp_dir = Path(tempfile.mkdtemp(prefix="work_order_upload_"))
            try:
                attachments = _decode_attachments(
                    request.get("attachments") or [], temp_dir
                )
                order = service.create_work_order(
                    creator_account_id=account_id,
                    assignee_account_id=int(
                        request.get("assignee_account_id") or 0
                    ),
                    assignee_username=str(
                        request.get("assignee_username") or ""
                    ),
                    title=str(request.get("title") or ""),
                    description=str(request.get("description") or ""),
                    priority=str(request.get("priority") or "一般"),
                    attachments=attachments,
                )
            finally:
                shutil.rmtree(temp_dir, ignore_errors=True)

            assignee = service.find_account(order["assigneeAccountId"])
            notification_result = (
                work_order_notification.send_work_order_notification(
                    order, assignee
                )
            )
            send({
                "type": "work_order_created",
                "success": True,
                "workOrder": order,
                "notification": notification_result,
            })
            return

        _error(send, request_type, "不支持的工单请求")
    except WorkOrderError as exc:
        _error(send, request_type, str(exc))
    except Exception as exc:
        logger.exception(f"处理工单请求失败：{request_type}")
        _error(send, request_type, f"处理工单请求失败：{exc}")
