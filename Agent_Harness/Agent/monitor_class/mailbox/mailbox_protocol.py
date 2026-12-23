"""钉钉信箱协议处理。

App 通过 ``mailbox_*`` 请求查询当前登录账号绑定的钉钉身份下的
持久化审批通知（approval_notifications），支持列表、详情、已读、
全部已读和软删除。未绑定钉钉或已解绑时功能不可用。
"""

from __future__ import annotations

import logging
from typing import Any


logger = logging.getLogger("agent_engine")


def _bool_value(value: Any) -> bool:
    if isinstance(value, bool):
        return value

    if isinstance(value, (int, float)):
        return bool(value)

    return str(value or "").strip().lower() in ("1", "true", "yes", "on")


def _int_value(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _send_error(
    send,
    request_type: str,
    message: str,
    *,
    need_dingtalk_login: bool = False,
) -> None:
    payload: dict[str, Any] = {
        "type": "mailbox_error",
        "request_type": str(request_type or ""),
        "success": False,
        "message": str(message or ""),
    }

    if need_dingtalk_login:
        payload["need_dingtalk_login"] = True

    send(payload)


def _event_ids_from_request(request: dict[str, Any]) -> list[str]:
    ids: list[str] = []
    single = str(request.get("event_id") or "").strip()

    if single:
        ids.append(single)

    raw_list = request.get("event_ids")

    if isinstance(raw_list, list):
        for item in raw_list:
            value = str(item or "").strip()
            if value and value not in ids:
                ids.append(value)

    return ids


def _enrich_event_detail(
    event_id: str,
    event_record: dict[str, Any] | None,
    process_instance_id: str,
) -> dict[str, Any] | None:
    """详情缺失时懒加载一次钉钉实例详情并回填事件库。"""
    if event_record is None:
        return event_record

    if event_record.get("detail") is not None:
        return event_record

    if str(event_record.get("detail_error") or "").strip():
        return event_record

    instance_id = str(
        process_instance_id
        or event_record.get("process_instance_id")
        or ""
    ).strip()

    if not instance_id:
        return event_record

    try:
        from config import DINGTALK_TIMEOUT
        from dingtalk_tools import _prepare_env, _run_async
        from ding_talk_class import ding_talk_mcp_tools
        from ding_talk_class.ding_talk_approval_monitor import (
            get_event_store,
        )

        event_store = get_event_store()

        if event_store.get_event(event_id) is None:
            return event_record

        _prepare_env()
        timeout = max(5, min(15, int(DINGTALK_TIMEOUT or 30)))
        detail = _run_async(
            ding_talk_mcp_tools.get_instance_detail(instance_id),
            timeout=timeout,
        )

        if not isinstance(detail, dict):
            raise RuntimeError("审批实例详情返回格式异常")

        event_store.update_detail(event_id, detail, "")
        refreshed = event_store.get_event(event_id)
        return refreshed or event_record
    except Exception as exc:
        logger.warning(
            f"钉钉信箱懒加载审批详情失败 event_id={event_id} "
            f"error={exc}"
        )

        try:
            from ding_talk_class.ding_talk_approval_monitor import (
                get_event_store,
            )

            event_store = get_event_store()
            event_store.update_detail(event_id, None, str(exc))
            refreshed = event_store.get_event(event_id)
            return refreshed or event_record
        except Exception:
            logger.exception("保存钉钉信箱详情失败原因失败")
            return event_record


def handle_mailbox_request(
    request: dict[str, Any],
    *,
    account: dict[str, Any] | None,
    send,
) -> None:
    """处理一条 ``mailbox_*`` 请求；始终向 send 回一个响应。"""
    request_type = str(request.get("type") or "")

    try:
        account_id = int((account or {}).get("account_id") or 0)
    except (TypeError, ValueError):
        account_id = 0

    if account_id <= 0:
        _send_error(send, request_type, "请先登录 App 账号")
        return

    try:
        from ding_talk_class.dingtalk_oauth import get_bound_identity
        from ding_talk_class.ding_talk_approval_notifier import (
            get_notifier,
        )

        binding = get_bound_identity(account_id) or {}
        uid = str(binding.get("dingtalk_user_id") or "").strip()

        if not uid:
            _send_error(
                send,
                request_type,
                "请先在连接设置中登录绑定钉钉后再使用钉钉信箱",
                need_dingtalk_login=True,
            )
            return

        store = get_notifier().store
        staff_name = str(binding.get("user_name") or "").strip() or uid

        if request_type == "mailbox_unread_count":
            unread = store.mailbox_unread_count(account_id)
            send({
                "type": "mailbox_unread_count_result",
                "success": True,
                "unreadCount": unread,
            })
            return

        if request_type == "mailbox_list":
            limit = max(1, min(100, _int_value(request.get("limit"), 50)))
            offset = max(0, _int_value(request.get("offset"), 0))
            unread_only = _bool_value(request.get("unread_only"))
            items = store.mailbox_items(
                account_id,
                limit=limit,
                offset=offset,
                unread_only=unread_only,
            )
            total = store.mailbox_total(
                account_id,
                unread_only=unread_only,
            )
            unread = store.mailbox_unread_count(account_id)
            send({
                "type": "mailbox_list_result",
                "success": True,
                "items": items,
                "total": total,
                "unreadCount": unread,
                "limit": limit,
                "offset": offset,
                "hasMore": offset + len(items) < total,
                "staffId": uid,
                "staffName": staff_name,
            })
            return

        if request_type == "mailbox_detail":
            event_id = str(request.get("event_id") or "").strip()

            if not event_id:
                _send_error(send, request_type, "缺少 event_id")
                return

            found = store.mailbox_detail(account_id, event_id)

            if found is None:
                _send_error(send, request_type, "邮件不存在或已删除")
                return

            item = found.get("item") or {}
            record = found.get("event")

            if record is not None:
                record = _enrich_event_detail(
                    event_id,
                    record,
                    str(item.get("processInstanceId") or ""),
                )

            detail = None
            detail_error = ""
            detail_pending = False

            if record is not None:
                from ding_talk_class.ding_talk_approval_monitor import (
                    format_event_for_tool,
                )

                formatted = format_event_for_tool(
                    record,
                    staff_name=staff_name,
                    include_raw=False,
                )
                detail = formatted.get("detail")
                detail_error = str(
                    formatted.get("detailError")
                    or record.get("detail_error")
                    or ""
                )
                detail_pending = bool(formatted.get("detailPending"))

                if detail is not None:
                    item["hasDetail"] = True
            elif item.get("processInstanceId"):
                detail_pending = True

            send({
                "type": "mailbox_detail_result",
                "success": True,
                "item": item,
                "detail": detail,
                "detailError": detail_error,
                "detailPending": detail_pending,
            })
            return

        if request_type == "mailbox_mark_read":
            ids = _event_ids_from_request(request)

            if not ids:
                _send_error(send, request_type, "缺少 event_id")
                return

            updated = store.mark_mailbox_read(account_id, ids)
            unread = store.mailbox_unread_count(account_id)
            send({
                "type": "mailbox_updated",
                "success": True,
                "action": "mark_read",
                "eventIds": ids,
                "updated": updated,
                "unreadCount": unread,
            })
            return

        if request_type == "mailbox_mark_all_read":
            updated = store.mark_mailbox_all_read(account_id)
            unread = store.mailbox_unread_count(account_id)
            send({
                "type": "mailbox_updated",
                "success": True,
                "action": "mark_all_read",
                "updated": updated,
                "unreadCount": unread,
            })
            return

        if request_type == "mailbox_delete":
            ids = _event_ids_from_request(request)

            if not ids:
                _send_error(send, request_type, "缺少 event_id")
                return

            updated = store.delete_mailbox_items(account_id, ids)
            unread = store.mailbox_unread_count(account_id)
            send({
                "type": "mailbox_updated",
                "success": True,
                "action": "delete",
                "eventIds": ids,
                "updated": updated,
                "unreadCount": unread,
            })
            return

        _send_error(send, request_type, "不支持的信箱请求")
    except Exception as exc:
        logger.exception(f"处理钉钉信箱请求失败：{request_type}")
        _send_error(send, request_type, f"处理钉钉信箱请求失败：{exc}")
