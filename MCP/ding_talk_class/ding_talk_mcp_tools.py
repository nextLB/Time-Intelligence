from __future__ import annotations

import asyncio
import os
import time
from typing import Any

import httpx
from mcp.server.fastmcp import FastMCP

DINGTALK_API_BASE = "https://api.dingtalk.com"
TEST_FORM_ONE_PROCESS_CODE = "PROC-9D512414-00B1-488C-A88D-B2EAB44872B0"

mcp = FastMCP("dingtalk-tools")

_access_token: str | None = None
_access_token_expires_at = 0.0
_token_lock = asyncio.Lock()


def get_required_env(name: str) -> str:
    value = os.getenv(name)
    if not value:
        raise RuntimeError(f"缺少环境变量：{name}")
    return value


async def get_access_token() -> str:
    global _access_token
    global _access_token_expires_at

    now = time.monotonic()
    if _access_token and now < _access_token_expires_at:
        return _access_token

    async with _token_lock:
        now = time.monotonic()
        if _access_token and now < _access_token_expires_at:
            return _access_token

        app_key = get_required_env("DINGTALK_CLIENT_ID")
        app_secret = get_required_env("DINGTALK_CLIENT_SECRET")

        async with httpx.AsyncClient(timeout=30) as client:
            response = await client.post(
                f"{DINGTALK_API_BASE}/v1.0/oauth2/accessToken",
                json={"appKey": app_key, "appSecret": app_secret},
            )

        if response.status_code != 200:
            raise RuntimeError(
                f"获取钉钉 accessToken 失败：HTTP {response.status_code}, {response.text[:500]}"
            )

        data = response.json()
        token = data.get("accessToken")
        if not token:
            raise RuntimeError(f"钉钉接口未返回 accessToken：{data}")

        expire_in = int(data.get("expireIn", 7200))
        _access_token = token
        _access_token_expires_at = time.monotonic() + max(expire_in - 300, 60)
        return token


@mcp.tool()
async def dingtalk_submit_test_form_one(
    originator_user_id: str,
    dept_id: int,
    reason: str,
    test_note: str,
    confirmed: bool,
) -> dict[str, Any]:
    if not confirmed:
        raise ValueError(
            "用户尚未明确确认发起审批。请确认审批内容后，将 confirmed 设置为 true。"
        )
    if not originator_user_id.strip():
        raise ValueError("originator_user_id 不能为空")
    if not reason.strip():
        raise ValueError("申请事由不能为空")
    if not test_note.strip():
        raise ValueError("测试说明不能为空")

    payload = {
        "processCode": TEST_FORM_ONE_PROCESS_CODE,
        "originatorUserId": originator_user_id,
        "deptId": dept_id,
        "formComponentValues": [
            {"name": "申请事由", "value": reason},
            {"name": "测试说明", "value": test_note},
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
            f"发起钉钉审批失败：HTTP {response.status_code}, {response.text[:1000]}"
        )

    data = response.json()
    instance_id = data.get("instanceId")
    if not instance_id:
        raise RuntimeError(f"钉钉接口未返回 instanceId：{data}")

    return {"success": True, "instanceId": instance_id, "message": "审批实例已成功发起"}


if __name__ == "__main__":
    mcp.run(transport="stdio")
