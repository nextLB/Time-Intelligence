from __future__ import annotations

import asyncio
import os
import time
from typing import Any

import httpx
from mcp.server.fastmcp import FastMCP


# 你刚才创建的“MCP联调测试一”模板
PROCESS_CODE = "PROC-9D512414-00B1-488C-A88D-B2EAB44872B0"

DINGTALK_API_BASE = "https://api.dingtalk.com"

mcp = FastMCP("dingtalk-approval")

# accessToken 缓存
_access_token: str | None = None
_access_token_expires_at = 0.0
_token_lock = asyncio.Lock()


def get_required_env(name: str) -> str:
    """读取必需的环境变量。"""
    value = os.getenv(name)

    if not value:
        raise RuntimeError(f"缺少环境变量：{name}")

    return value


async def get_access_token() -> str:
    """
    获取企业内部应用的 accessToken。

    token 通常有效期为 7200 秒。
    这里进行内存缓存，并提前 300 秒刷新。
    """
    global _access_token
    global _access_token_expires_at

    now = time.monotonic()

    if _access_token and now < _access_token_expires_at:
        return _access_token

    async with _token_lock:
        now = time.monotonic()

        # 等待锁期间，其他请求可能已经刷新了 token
        if _access_token and now < _access_token_expires_at:
            return _access_token

        app_key = get_required_env("DINGTALK_CLIENT_ID")
        app_secret = get_required_env("DINGTALK_CLIENT_SECRET")

        async with httpx.AsyncClient(timeout=30) as client:
            response = await client.post(
                f"{DINGTALK_API_BASE}/v1.0/oauth2/accessToken",
                json={
                    "appKey": app_key,
                    "appSecret": app_secret,
                },
            )

        if response.status_code != 200:
            raise RuntimeError(
                "获取钉钉 accessToken 失败："
                f"HTTP {response.status_code}, "
                f"{response.text[:500]}"
            )

        data = response.json()
        token = data.get("accessToken")

        if not token:
            raise RuntimeError(
                f"钉钉接口未返回 accessToken：{data}"
            )

        expire_in = int(data.get("expireIn", 7200))

        _access_token = token
        _access_token_expires_at = (
            time.monotonic() + max(expire_in - 300, 60)
        )

        return token


@mcp.tool()
async def dingtalk_start_test_approval(
    originator_user_id: str,
    dept_id: int,
    reason: str,
    test_note: str,
    confirmed: bool,
) -> dict[str, Any]:
    """
    使用“MCP联调测试一”模板发起钉钉 OA 审批。

    该工具会创建真实审批实例。
    调用前必须向用户展示发起人、部门、申请事由和测试说明，
    只有用户明确确认后，才能将 confirmed 设置为 true。

    参数：
        originator_user_id:
            审批发起人的钉钉 userId，不是姓名或手机号。

        dept_id:
            发起人所在部门 ID。
            如果发起人属于根部门，传 -1；
            否则必须传真实部门 ID。

        reason:
            写入模板“申请事由”字段。

        test_note:
            写入模板“测试说明”字段。

        confirmed:
            用户是否明确确认发起审批。
            false 时不会调用钉钉接口。

    返回：
        包含 success、instanceId 和 message 的字典。
    """
    if not confirmed:
        raise ValueError(
            "用户尚未明确确认发起审批。"
            "请确认审批内容后，将 confirmed 设置为 true。"
        )

    if not originator_user_id.strip():
        raise ValueError("originator_user_id 不能为空")

    if not reason.strip():
        raise ValueError("申请事由不能为空")

    if not test_note.strip():
        raise ValueError("测试说明不能为空")

    # 不传 approvers，使用 OA 后台配置的固定审批人流程
    payload = {
        "processCode": PROCESS_CODE,
        "originatorUserId": originator_user_id,
        "deptId": dept_id,
        "formComponentValues": [
            {
                "name": "申请事由",
                "value": reason,
            },
            {
                "name": "测试说明",
                "value": test_note,
            },
        ],
    }

    access_token = await get_access_token()

    async with httpx.AsyncClient(timeout=30) as client:
        response = await client.post(
            f"{DINGTALK_API_BASE}/v1.0/workflow/processInstances",
            headers={
                "x-acs-dingtalk-access-token": access_token,
                "Content-Type": "application/json",
            },
            json=payload,
        )

    if response.status_code != 200:
        raise RuntimeError(
            "发起钉钉审批失败："
            f"HTTP {response.status_code}, "
            f"{response.text[:1000]}"
        )

    data = response.json()
    instance_id = data.get("instanceId")

    if not instance_id:
        raise RuntimeError(
            f"钉钉接口未返回 instanceId：{data}"
        )

    return {
        "success": True,
        "instanceId": instance_id,
        "message": "审批实例已成功发起",
    }


if __name__ == "__main__":
    # stdio 模式由 MCP Client 自动启动。
    # 不要在这里使用 print()，stdout 需要留给 MCP 协议。
    mcp.run(transport="stdio")
