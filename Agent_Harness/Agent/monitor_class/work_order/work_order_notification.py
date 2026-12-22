"""工单钉钉工作通知（MVP：纯文本通知，不携带附件二进制）。"""

from __future__ import annotations

import logging
import os
from typing import Any

import httpx

from dingtalk_tools import _prepare_env, _run_async


logger = logging.getLogger("agent_engine")

WORK_NOTIFICATION_URL = (
    "https://oapi.dingtalk.com/topapi/message/corpconversation/asyncsend_v2"
)


def _build_content(order: dict[str, Any]) -> str:
    description = str(order.get("description") or "").strip()
    if len(description) > 300:
        description = description[:300] + "…"
    attachment_count = len(order.get("attachments") or [])

    lines = [
        "【新工单】" + str(order.get("title") or ""),
        f"工单号：{order.get('id') or ''}",
        f"创建人：{order.get('creatorName') or order.get('creatorAccountId') or ''}",
        f"优先级：{order.get('priority') or ''}",
    ]
    if attachment_count:
        lines.append(f"附件：{attachment_count} 个（请在 HarnessApp 查看/下载）")
    if description:
        lines.append("说明：" + description)
    lines.append("请打开 HarnessApp 查看并处理该工单。")
    return "\n".join(lines)


async def _send_async(
    dingtalk_user_id: str,
    content: str,
    agent_id: int,
) -> dict[str, Any]:
    from ding_talk_class import ding_talk_mcp_tools

    token = await ding_talk_mcp_tools.get_access_token()

    async with httpx.AsyncClient(timeout=30) as client:
        response = await client.post(
            WORK_NOTIFICATION_URL,
            params={"access_token": token},
            json={
                "agent_id": int(agent_id),
                "userid_list": dingtalk_user_id,
                "msg": {
                    "msgtype": "text",
                    "text": {"content": content},
                },
            },
        )

    try:
        data = response.json()
    except Exception:
        data = {}

    if response.status_code != 200 or int(data.get("errcode", 0) or 0) != 0:
        raise RuntimeError(
            f"钉钉工作通知发送失败：HTTP {response.status_code} "
            f"{data.get('errmsg') or response.text[:300]}"
        )

    return {
        "success": True,
        "errcode": int(data.get("errcode", 0) or 0),
        "errmsg": str(data.get("errmsg") or ""),
        "taskId": data.get("task_id"),
    }


# 创建工单后单独发送钉钉工作通知。通知失败时应先确认工单是否已经创建，避免重复建单。
def send_work_order_notification(
    order: dict[str, Any],
    assignee: dict[str, Any] | None,
) -> dict[str, Any]:
    """给工单负责人发送钉钉工作通知；失败返回说明而不抛异常。"""
    if not assignee:
        return {
            "success": False,
            "message": "负责人账号不存在，未发送钉钉工作通知",
        }

    dingtalk_user_id = str(assignee.get("dingtalkUserId") or "").strip()
    # 负责人没有绑定钉钉时跳过通知，避免误发给其他账号。
    if not dingtalk_user_id:
        return {
            "success": False,
            "message": "负责人未配置钉钉 userId，未发送钉钉工作通知",
        }

    agent_id_text = os.getenv("DINGTALK_AGENT_ID", "").strip()
    try:
        agent_id = int(agent_id_text)
    except ValueError:
        return {
            "success": False,
            "message": "未配置 DINGTALK_AGENT_ID，未发送钉钉工作通知",
        }

    try:
        _prepare_env()
        result = _run_async(
            _send_async(
                dingtalk_user_id,
                _build_content(order),
                agent_id,
            ),
            35,
        )
        logger.info(
            f"工单钉钉工作通知已发送 work_order_id={order.get('id')} "
            f"assignee={assignee.get('accountId')}"
        )
        return result
    except Exception as exc:
        logger.exception(
            f"发送工单钉钉工作通知失败 work_order_id={order.get('id')}"
        )
        return {
            "success": False,
            "message": f"钉钉工作通知发送失败：{exc}",
        }
