from __future__ import annotations

import asyncio
import json
import os
import time
from typing import Any

import httpx
from mcp.server.fastmcp import FastMCP

DINGTALK_API_BASE = "https://api.dingtalk.com"
DINGTALK_OAPI_BASE = "https://oapi.dingtalk.com"
TEST_FORM_ONE_PROCESS_CODE = "PROC-9D512414-00B1-488C-A88D-B2EAB44872B0"
TEMPLATE_LIST_PATH = "/v1.0/workflow/processes/userVisibilities/templates"
FORM_SCHEMA_PATH = "/v1.0/workflow/forms/schemas/processCodes"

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


# ==================== 通用请求封装（待审批查询 / 审批操作共用）====================

async def dingtalk_request(
    method: str,
    path: str,
    **kwargs: Any,
) -> dict[str, Any]:
    """统一调用钉钉新版 OpenAPI。"""
    access_token = await get_access_token()

    headers = dict(kwargs.pop("headers", {}))
    headers["x-acs-dingtalk-access-token"] = access_token
    headers["Content-Type"] = "application/json"

    async with httpx.AsyncClient(timeout=30) as client:
        response = await client.request(
            method,
            f"{DINGTALK_API_BASE}{path}",
            headers=headers,
            **kwargs,
        )

    if response.status_code != 200:
        raise RuntimeError(
            f"钉钉接口调用失败：{method} {path}，"
            f"HTTP {response.status_code}, "
            f"{response.text[:1500]}"
        )

    data = response.json()

    if not isinstance(data, dict):
        raise RuntimeError(f"钉钉返回格式异常：{data}")

    return data


async def get_instance_detail(
    process_instance_id: str,
) -> dict[str, Any]:
    """查询单个审批实例详情。"""
    data = await dingtalk_request(
        "GET",
        "/v1.0/workflow/processInstances",
        params={"processInstanceId": process_instance_id},
    )

    result = data.get("result")

    if not isinstance(result, dict):
        raise RuntimeError(f"审批实例详情返回异常：{data}")

    return result


# ==================== 工具：查询待审批任务 ====================

@mcp.tool()
async def dingtalk_list_pending_approvals(
    user_id: str,
    process_codes: list[str],
    days: int = 120,
) -> dict[str, Any]:
    """查询指定用户在指定审批模板中的待处理任务。

    流程：
    1. 按 processCode 查询运行中的审批实例；
    2. 获取每个实例详情；
    3. 筛选 userId 等于指定用户且状态为 RUNNING 的任务。

    注意：标准版只能查询传入的审批模板，不能自动发现企业全部模板。
    days 最大为 120。

    参数：
        user_id: 要查询的钉钉 userId。
        process_codes: 审批模板 processCode 列表。
        days: 查询最近多少天的运行中实例，范围 1-120，默认 120。

    返回：
        success、count、items。
    """
    if not user_id.strip():
        raise ValueError("user_id 不能为空")

    if not process_codes:
        raise ValueError("process_codes 不能为空")

    if not 1 <= days <= 120:
        raise ValueError("days 必须在 1 到 120 之间")

    now_ms = int(time.time() * 1000)
    start_ms = now_ms - days * 24 * 60 * 60 * 1000

    items: list[dict[str, Any]] = []
    seen_tasks: set[tuple[str, str]] = set()

    for process_code in process_codes:
        if not process_code.strip():
            continue

        next_token = 0

        while True:
            data = await dingtalk_request(
                "POST",
                "/v1.0/workflow/processes/instanceIds/query",
                json={
                    "processCode": process_code,
                    "startTime": start_ms,
                    "endTime": now_ms,
                    "nextToken": next_token,
                    "maxResults": 20,
                    "statuses": ["RUNNING"],
                },
            )

            result = data.get("result") or {}
            instance_ids = result.get("list") or []

            for instance_id in instance_ids:
                detail = await get_instance_detail(str(instance_id))

                tasks = detail.get("tasks") or []

                for task in tasks:
                    task_user_id = str(task.get("userId") or "")
                    task_status = str(task.get("status") or "")
                    task_id = str(task.get("taskId") or "")

                    if task_user_id != user_id:
                        continue

                    if task_status != "RUNNING":
                        continue

                    unique_key = (str(instance_id), task_id)

                    if unique_key in seen_tasks:
                        continue

                    seen_tasks.add(unique_key)

                    items.append(
                        {
                            "processCode": process_code,
                            "processInstanceId": str(instance_id),
                            "taskId": task.get("taskId"),
                            "taskStatus": task_status,
                            "title": detail.get("title"),
                            "instanceStatus": detail.get("status"),
                            "originatorUserId": detail.get(
                                "originatorUserId"
                            ),
                            "originatorDeptName": detail.get(
                                "originatorDeptName"
                            ),
                            "processCreateTime": detail.get("createTime"),
                            "taskCreateTime": task.get("createTime"),
                            "formComponentValues": detail.get(
                                "formComponentValues"
                            )
                            or [],
                            "pcUrl": task.get("pcUrl"),
                            "mobileUrl": task.get("mobileUrl"),
                        }
                    )

            new_token = result.get("nextToken")

            if new_token in (None, "", 0, "0"):
                break

            next_token = int(new_token)

    items.sort(key=lambda item: str(item.get("taskCreateTime") or ""))

    return {
        "success": True,
        "count": len(items),
        "items": items,
        "scope": {
            "userId": user_id,
            "processCodes": process_codes,
            "days": days,
        },
    }


# ==================== 工具：同意 / 拒绝审批任务 ====================

@mcp.tool()
async def dingtalk_execute_approval_task(
    process_instance_id: str,
    task_id: int,
    actioner_user_id: str,
    result: str,
    remark: str,
    confirmed: bool,
) -> dict[str, Any]:
    """同意或拒绝一条钉钉审批任务。

    这是会真实改变审批状态的写操作。
    只有用户明确确认后，才能将 confirmed 设置为 true。

    result 只能为：agree（同意）或 refuse（拒绝）。
    remark 为审批意见；空字符串时不会向钉钉发送 remark 字段
    （钉钉不接受空字符串的审批意见）。

    执行前会重新查询实例详情，并确认：
    1. taskId 属于该审批实例；
    2. actioner_user_id 是该任务处理人；
    3. 任务状态仍为 RUNNING。
    """
    if not confirmed:
        raise ValueError("用户尚未明确确认操作，已取消。")

    if result not in {"agree", "refuse"}:
        raise ValueError("result 必须是 agree 或 refuse")

    if not process_instance_id.strip():
        raise ValueError("process_instance_id 不能为空")

    if not actioner_user_id.strip():
        raise ValueError("actioner_user_id 不能为空")

    clean_remark = remark.strip()

    if len(clean_remark) > 1024:
        raise ValueError("审批意见不能超过 1024 个字符")

    detail = await get_instance_detail(process_instance_id)

    tasks = detail.get("tasks") or []

    matched_task = next(
        (
            task
            for task in tasks
            if str(task.get("taskId") or "") == str(task_id)
            and str(task.get("userId") or "") == actioner_user_id
            and str(task.get("status") or "") == "RUNNING"
        ),
        None,
    )

    if matched_task is None:
        raise RuntimeError(
            "未找到属于该用户的待处理任务。"
            "任务可能已处理、已取消，或 taskId 不正确。"
        )

    payload: dict[str, Any] = {
        "processInstanceId": process_instance_id,
        "taskId": int(task_id),
        "actionerUserId": actioner_user_id,
        "result": result,
    }

    if clean_remark:
        payload["remark"] = clean_remark

    data = await dingtalk_request(
        "POST",
        "/v1.0/workflow/processInstances/execute",
        json=payload,
    )

    return {
        "success": bool(data.get("success")),
        "operationResult": data.get("result"),
        "result": result,
        "processInstanceId": process_instance_id,
        "taskId": int(task_id),
        "actionerUserId": actioner_user_id,
        "remark": clean_remark or None,
        "message": (
            "审批任务操作成功"
            if data.get("success")
            else "钉钉未确认操作成功"
        ),
        "rawResponse": data,
    }


# ==================== 通用请求封装（旧版 topapi，access_token 走查询参数）====================

async def dingtalk_topapi_request(
    path: str,
    json_body: dict[str, Any],
) -> dict[str, Any]:
    """调用钉钉旧版 topapi（oapi.dingtalk.com）。"""
    access_token = await get_access_token()

    async with httpx.AsyncClient(timeout=30) as client:
        response = await client.post(
            f"{DINGTALK_OAPI_BASE}{path}",
            params={"access_token": access_token},
            json=json_body,
        )

    if response.status_code != 200:
        raise RuntimeError(
            f"钉钉接口调用失败：POST {path}，"
            f"HTTP {response.status_code}, {response.text[:1500]}"
        )

    data = response.json()

    if not isinstance(data, dict):
        raise RuntimeError(f"钉钉返回格式异常：{data}")

    if data.get("errcode") not in (0, None):
        raise RuntimeError(
            f"钉钉接口返回错误：errcode={data.get('errcode')}, "
            f"errmsg={data.get('errmsg')}"
        )

    return data


# ==================== 工具：按名称搜索用户 ====================

@mcp.tool()
async def dingtalk_search_user_by_name(
    query_word: str,
    offset: int = 0,
    size: int = 20,
    full_match_field: int = 1,
) -> dict[str, Any]:
    """根据姓名（或姓名拼音/英文名）搜索钉钉用户，返回匹配的 userId 列表。

    参数：
        query_word: 搜索关键词，通常是姓名。
        offset: 分页页码，从 0 开始，默认 0。
        size: 分页大小，范围 1-100，默认 20。
        full_match_field: 1 精确匹配姓名，0 模糊匹配，默认 1。

    返回：
        success、queryWord、count、userIds、hasMore、totalCount。

    所需权限：
        搜索企业通讯录的权限。
    """
    query_word = query_word.strip()

    if not query_word:
        raise ValueError("query_word 不能为空")

    if offset < 0:
        raise ValueError("offset 不能小于 0")

    if not 1 <= size <= 100:
        raise ValueError("size 必须在 1 到 100 之间")

    if full_match_field not in (0, 1):
        raise ValueError("full_match_field 只能为 0（模糊）或 1（精确）")

    data = await dingtalk_request(
        "POST",
        "/v1.0/contact/users/search",
        json={
            "queryWord": query_word,
            "offset": offset,
            "size": size,
            "fullMatchField": full_match_field,
        },
    )

    raw_list = data.get("list") or []

    user_ids: list[str] = []
    for item in raw_list:
        if isinstance(item, dict):
            uid = item.get("userId") or item.get("userid") or ""
        else:
            uid = item

        uid = str(uid or "").strip()

        if uid and uid not in user_ids:
            user_ids.append(uid)

    return {
        "success": True,
        "queryWord": query_word,
        "count": len(user_ids),
        "userIds": user_ids,
        "hasMore": bool(data.get("hasMore")),
        "totalCount": data.get("totalCount"),
    }


# ==================== 工具：查询用户详情（含部门 ID）====================

@mcp.tool()
async def dingtalk_get_user_detail(
    user_id: str,
    language: str = "zh_CN",
) -> dict[str, Any]:
    """根据 userId 获取钉钉用户详情，包含姓名和所在部门 ID 列表。

    参数：
        user_id: 钉钉 userId（不是姓名或手机号）。
            可先调用 dingtalk_search_user_by_name 获取。
        language: 通讯录语言，zh_CN（默认）或 en_US。

    返回：
        success、userId、name、departmentIds、raw。

    所需权限：
        成员信息读权限。
    """
    user_id = user_id.strip()

    if not user_id:
        raise ValueError("user_id 不能为空")

    if language not in ("zh_CN", "en_US"):
        raise ValueError("language 只能为 zh_CN 或 en_US")

    data = await dingtalk_topapi_request(
        "/topapi/v2/user/get",
        {
            "userid": user_id,
            "language": language,
        },
    )

    user = data.get("result")

    if not isinstance(user, dict):
        raise RuntimeError(f"钉钉未返回用户详情：{data}")

    raw_dept = user.get("dept_id_list") or user.get("deptIdList") or []

    if not isinstance(raw_dept, list):
        raw_dept = [raw_dept]

    department_ids: list[int] = []
    for value in raw_dept:
        try:
            dept_id = int(value)
        except (TypeError, ValueError):
            continue

        if dept_id not in department_ids:
            department_ids.append(dept_id)

    return {
        "success": True,
        "userId": user.get("userid") or user_id,
        "name": user.get("name") or "",
        "departmentIds": department_ids,
        "raw": user,
    }


# ==================== 工具：审批模板与表单 schema ====================

def normalize_template(
    raw: Any,
    include_raw: bool = False,
) -> dict[str, Any]:
    if not isinstance(raw, dict):
        result: dict[str, Any] = {
            "name": "",
            "processCode": "",
        }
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
            normalize_schema_control(
                child,
                include_raw=include_raw,
            )
            for child in children
        ]

    if include_raw:
        result["raw"] = raw

    return result


@mcp.tool()
async def dingtalk_list_user_visible_approval_templates(
    user_id: str,
    max_results: int = 100,
    next_token: int = 0,
    include_raw: bool = False,
) -> dict[str, Any]:
    """列出指定钉钉用户可见的全部审批表单/模板，并自动分页。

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
            raise RuntimeError(
                "分页次数超过 1000，已停止以避免无限循环"
            )

        params: dict[str, Any] = {
            "maxResults": max_results,
            "nextToken": current_token,
        }
        if user_id:
            params["userId"] = user_id

        data = await dingtalk_request(
            "GET",
            TEMPLATE_LIST_PATH,
            params=params,
        )
        raw_responses.append(data)

        result = data.get("result")
        if not isinstance(result, dict):
            raise RuntimeError(f"钉钉返回结果格式异常：{data}")

        raw_items = result.get("processList") or []
        if not isinstance(raw_items, list):
            raise RuntimeError(
                f"钉钉返回的 processList 格式异常：{data}"
            )

        for raw_item in raw_items:
            item = normalize_template(
                raw_item,
                include_raw=include_raw,
            )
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
            raise RuntimeError(
                f"钉钉返回了无法识别的 nextToken：{token}"
            )

        if new_token == current_token:
            raise RuntimeError(
                "钉钉返回的 nextToken 未推进，"
                f"仍为 {new_token}，已停止以避免死循环"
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


@mcp.tool()
async def dingtalk_get_approval_form_schema(
    process_code: str,
    include_raw: bool = False,
) -> dict[str, Any]:
    """根据 processCode 获取钉钉审批表单的详细 schema。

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

    data = await dingtalk_request(
        "GET",
        FORM_SCHEMA_PATH,
        params={"processCode": process_code},
    )

    result = data.get("result")
    if not isinstance(result, dict):
        raise RuntimeError(f"钉钉返回结果格式异常：{data}")

    schema_content = result.get("schemaContent")
    if not isinstance(schema_content, dict):
        schema_content = {}

    raw_items = schema_content.get("items") or []
    if not isinstance(raw_items, list):
        raise RuntimeError(
            f"钉钉返回的 schema items 格式异常：{data}"
        )

    controls = [
        normalize_schema_control(
            item,
            include_raw=include_raw,
        )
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


if __name__ == "__main__":
    mcp.run(transport="stdio")
