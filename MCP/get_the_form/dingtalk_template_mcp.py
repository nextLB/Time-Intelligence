from __future__ import annotations

import asyncio
import json
import os
import time
from typing import Any

import httpx
from mcp.server.fastmcp import FastMCP


mcp = FastMCP("dingtalk-approval-template")

DINGTALK_API_BASE = "https://api.dingtalk.com"
TEMPLATE_LIST_PATH = "/v1.0/workflow/processes/userVisibilities/templates"
FORM_SCHEMA_PATH = "/v1.0/workflow/forms/schemas/processCodes"

_access_token: str | None = None
_access_token_expires_at = 0.0
_token_lock = asyncio.Lock()


def get_required_env(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise RuntimeError(f"缺少环境变量：{name}")
    if value.startswith("请填写") or value.startswith("YOUR_"):
        raise RuntimeError(f"请先在 Client 配置区填写有效的 {name}")
    return value


def format_api_error(response: httpx.Response) -> str:
    try:
        data = response.json()
    except ValueError:
        return response.text[:1500]

    if isinstance(data, dict):
        code = data.get("code") or data.get("errorCode") or ""
        message = data.get("message") or data.get("errorMsg") or ""
        detail = ": ".join(str(part) for part in (code, message) if part)
        return detail or str(data)

    return str(data)


async def get_access_token() -> str:
    global _access_token, _access_token_expires_at

    if _access_token and time.monotonic() < _access_token_expires_at:
        return _access_token

    async with _token_lock:
        if _access_token and time.monotonic() < _access_token_expires_at:
            return _access_token

        async with httpx.AsyncClient(timeout=30) as client:
            response = await client.post(
                f"{DINGTALK_API_BASE}/v1.0/oauth2/accessToken",
                json={
                    "appKey": get_required_env("DINGTALK_CLIENT_ID"),
                    "appSecret": get_required_env("DINGTALK_CLIENT_SECRET"),
                },
            )

        if response.status_code != 200:
            raise RuntimeError(
                "获取 accessToken 失败："
                f"HTTP {response.status_code}，{format_api_error(response)}"
            )

        data = response.json()
        token = data.get("accessToken")
        if not token:
            raise RuntimeError(f"钉钉未返回 accessToken：{data}")

        expire_in = int(data.get("expireIn", 7200))
        _access_token = token
        _access_token_expires_at = time.monotonic() + max(expire_in - 300, 60)
        return token


async def dingtalk_template_request(
    user_id: str,
    max_results: int,
    next_token: int,
) -> dict[str, Any]:
    access_token = await get_access_token()

    params: dict[str, Any] = {
        "maxResults": max_results,
        "nextToken": next_token,
    }
    if user_id:
        params["userId"] = user_id

    headers = {
        "x-acs-dingtalk-access-token": access_token,
        "Content-Type": "application/json",
    }

    url = f"{DINGTALK_API_BASE}{TEMPLATE_LIST_PATH}"

    async with httpx.AsyncClient(timeout=30) as client:
        response = await client.get(url, params=params, headers=headers)

    if response.status_code != 200:
        raise RuntimeError(
            "获取用户可见审批模板失败："
            f"HTTP {response.status_code}，{format_api_error(response)}"
        )

    data = response.json()
    if not isinstance(data, dict):
        raise RuntimeError(f"钉钉返回格式异常：{data}")

    return data


async def dingtalk_form_schema_request(process_code: str) -> dict[str, Any]:
    access_token = await get_access_token()

    params = {"processCode": process_code}
    headers = {
        "x-acs-dingtalk-access-token": access_token,
        "Content-Type": "application/json",
    }

    url = f"{DINGTALK_API_BASE}{FORM_SCHEMA_PATH}"

    async with httpx.AsyncClient(timeout=30) as client:
        response = await client.get(url, params=params, headers=headers)

    if response.status_code != 200:
        raise RuntimeError(
            "获取表单 schema 失败："
            f"HTTP {response.status_code}，{format_api_error(response)}"
        )

    data = response.json()
    if not isinstance(data, dict):
        raise RuntimeError(f"钉钉返回格式异常：{data}")

    return data


def normalize_template(raw: Any, include_raw: bool = False) -> dict[str, Any]:
    if not isinstance(raw, dict):
        result: dict[str, Any] = {"name": "", "processCode": ""}
        if include_raw:
            result["raw"] = raw
        return result

    result = {
        "name": raw.get("name") or "",
        "url": raw.get("url") or "",
        "iconUrl": raw.get("iconUrl") or "",
        "processCode": raw.get("processCode") or "",
        "dirId": raw.get("dirId") or "",
        "dirName": raw.get("dirName") or "",
    }
    if include_raw:
        result["raw"] = raw
    return result


def normalize_schema_control(
    raw: Any,
    include_raw: bool = False,
) -> dict[str, Any]:
    if not isinstance(raw, dict):
        result: dict[str, Any] = {"componentName": ""}
        if include_raw:
            result["raw"] = raw
        return result

    props = raw.get("props")
    if not isinstance(props, dict):
        props = {}

    raw_options = props.get("options") or []
    if not isinstance(raw_options, list):
        raw_options = []

    option_items: list[Any] = []
    for option in raw_options:
        if isinstance(option, str) and option.strip().startswith("{"):
            try:
                parsed = json.loads(option)
            except json.JSONDecodeError:
                parsed = None
            if isinstance(parsed, dict):
                option_items.append(parsed)
                continue
        option_items.append(option)

    options: list[Any] = []
    for option in option_items:
        if isinstance(option, dict):
            options.append(
                option.get("value") or option.get("key") or option
            )
        else:
            options.append(option)

    result: dict[str, Any] = {
        "componentName": raw.get("componentName") or "",
        "id": props.get("id") or "",
        "label": props.get("label") or "",
        "bizAlias": props.get("bizAlias") or "",
        "required": bool(props.get("required", False)),
        "placeholder": props.get("placeholder") or "",
        "options": options,
        "optionItems": option_items,
        "unit": props.get("unit") or "",
        "format": props.get("format") or "",
        "align": props.get("align") or "",
        "tableViewMode": props.get("tableViewMode") or "",
    }

    for key in ("value", "content", "text"):
        value = props.get(key)
        if value not in (None, ""):
            result["text"] = value
            break

    children = raw.get("children")
    if isinstance(children, list) and children:
        result["children"] = [
            normalize_schema_control(child, include_raw=include_raw)
            for child in children
        ]

    if include_raw:
        result["raw"] = raw

    return result


@mcp.tool()
async def dingtalk_get_approval_form_schema(
    process_code: str,
    include_raw: bool = False,
) -> dict[str, Any]:
    """
    根据 processCode 获取钉钉审批表单的详细 schema（表单结构/控件样式）。

    参数：
        process_code:
            审批表单的唯一码，通常以 PROC- 开头。
            可先调用 dingtalk_list_user_visible_approval_templates 获取。
        include_raw:
            是否附带钉钉返回的原始 schema 字段，默认 False。

    返回：
        success、processCode、name、memo、status、icon、创建人、时间，
        以及 controls 控件列表。每个控件包含：
        componentName、id、label、bizAlias、required、placeholder、
        options、unit、format、align、tableViewMode、children。

    所需权限：
        工作流模板读权限（Workflow.Form.Read）。
    """
    process_code = process_code.strip()
    if not process_code:
        raise ValueError("process_code 不能为空")

    data = await dingtalk_form_schema_request(process_code)

    result = data.get("result")
    if not isinstance(result, dict):
        raise RuntimeError(f"钉钉返回结果格式异常：{data}")

    schema_content = result.get("schemaContent")
    if not isinstance(schema_content, dict):
        schema_content = {}

    raw_items = schema_content.get("items") or []
    if not isinstance(raw_items, list):
        raise RuntimeError(f"钉钉返回的 schema items 格式异常：{data}")

    controls = [
        normalize_schema_control(item, include_raw=include_raw)
        for item in raw_items
    ]

    normalized: dict[str, Any] = {
        "success": True,
        "processCode": result.get("formCode") or process_code,
        "name": result.get("name") or "",
        "memo": result.get("memo") or "",
        "status": result.get("status") or "",
        "icon": result.get("icon") or "",
        "creatorUserId": result.get("creatorUserId") or "",
        "gmtCreate": result.get("gmtCreate") or "",
        "gmtModified": result.get("gmtModified") or "",
        "formCode": result.get("formCode") or "",
        "formUuid": result.get("formUuid") or "",
        "appUuid": result.get("appUuid") or "",
        "schemaTitle": schema_content.get("title") or "",
        "schemaIcon": schema_content.get("icon") or "",
        "controls": controls,
        "controlCount": len(controls),
    }

    if include_raw:
        normalized["raw"] = result

    return normalized


@mcp.tool()
async def dingtalk_list_user_visible_approval_templates(
    user_id: str,
    max_results: int = 100,
    next_token: int = 0,
    include_raw: bool = False,
) -> dict[str, Any]:
    """
    列出指定钉钉用户可见的全部审批表单/模板，并自动分页。

    参数：
        user_id:
            要查询的钉钉员工 userId。
            留空字符串时查询企业下所有审批表单。
        max_results:
            每页数量，范围 1-100。
        next_token:
            起始分页游标，首次查询传 0。
            通常无需修改，工具会自动翻页直到取完所有表单。
        include_raw:
            是否在每个表单里附带钉钉返回的原始字段，默认 False。

    返回：
        success、userId、count、items、processCodes、pageCount、scope。
        items 中每项包含 name、processCode、url、iconUrl、dirId、dirName。

    所需权限：
        企业内部应用或第三方企业应用的“工作流模板读权限”。
    """
    user_id = user_id.strip()

    if not 1 <= max_results <= 100:
        raise ValueError("max_results 必须在 1 到 100 之间")

    if next_token < 0:
        raise ValueError("next_token 不能小于 0")

    items: list[dict[str, Any]] = []
    seen_process_codes: set[str] = set()
    page_count = 0
    current_token = next_token
    raw_responses: list[dict[str, Any]] = []

    while True:
        page_count += 1
        if page_count > 1000:
            raise RuntimeError("分页次数超过 1000，已停止以避免无限循环")

        data = await dingtalk_template_request(
            user_id=user_id,
            max_results=max_results,
            next_token=current_token,
        )
        raw_responses.append(data)

        result = data.get("result")
        if not isinstance(result, dict):
            raise RuntimeError(f"钉钉返回结果格式异常：{data}")

        raw_items = result.get("processList") or []
        if not isinstance(raw_items, list):
            raise RuntimeError(f"钉钉返回的 processList 格式异常：{data}")

        for raw_item in raw_items:
            item = normalize_template(raw_item, include_raw=include_raw)
            process_code = str(item.get("processCode") or "")
            if process_code and process_code in seen_process_codes:
                continue
            if process_code:
                seen_process_codes.add(process_code)
            items.append(item)

        token = result.get("nextToken")
        if token in (None, "", 0, "0"):
            break

        try:
            new_token = int(token)
        except (TypeError, ValueError):
            raise RuntimeError(f"钉钉返回了无法识别的 nextToken：{token}")

        if new_token == current_token:
            raise RuntimeError(
                f"钉钉返回的 nextToken 未推进，仍为 {new_token}，已停止以避免死循环"
            )

        current_token = new_token

    process_codes = [
        str(item["processCode"])
        for item in items
        if item.get("processCode")
    ]

    return {
        "success": True,
        "userId": user_id or None,
        "count": len(items),
        "items": items,
        "processCodes": process_codes,
        "pageCount": page_count,
        "scope": {
            "userId": user_id or None,
            "maxResults": max_results,
            "startNextToken": next_token,
        },
        "rawResponses": raw_responses,
    }


if __name__ == "__main__":
    mcp.run(transport="stdio")
