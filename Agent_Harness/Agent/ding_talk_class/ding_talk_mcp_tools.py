from __future__ import annotations

import asyncio
import json
import os
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx
from mcp.server.fastmcp import FastMCP

DINGTALK_API_BASE = "https://api.dingtalk.com"
DINGTALK_OAPI_BASE = "https://oapi.dingtalk.com"
TEST_FORM_ONE_PROCESS_CODE = "PROC-9D512414-00B1-488C-A88D-B2EAB44872B0"
TEMPLATE_LIST_PATH = "/v1.0/workflow/processes/userVisibilities/templates"
FORM_SCHEMA_PATH = "/v1.0/workflow/forms/schemas/processCodes"
CREATE_INSTANCE_PATH = "/v1.0/workflow/processInstances"
FORECAST_PATH = "/v1.0/workflow/processes/forecast"

# 审批附件：审批钉盘空间 + 存储上传三步
APPROVAL_ATTACHMENT_SPACE_PATH = (
    "/v1.0/workflow/processInstances/spaces/infos/query"
)
STORAGE_UPLOAD_INFO_PATH = (
    "/v1.0/storage/spaces/{space_id}/files/uploadInfos/query"
)
STORAGE_COMMIT_PATH = (
    "/v1.0/storage/spaces/{space_id}/files/commit"
)

# 钉钉企业时区（中国，UTC+8）
CHINA_TZ = timezone(timedelta(hours=8))

DATETIME_FORMATS = (
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%d %H:%M",
    "%Y-%m-%dT%H:%M:%S",
    "%Y-%m-%dT%H:%M",
    "%Y/%m/%d %H:%M:%S",
    "%Y/%m/%d %H:%M",
    "%Y-%m-%d",
    "%Y/%m/%d",
)

# 这些是钉钉业务/假勤套件，公开“发起审批实例”接口不支持自动提交
SUITE_COMPONENTS = {
    "DDBizSuite",
    "DDHolidayField",
    "InvoiceField",
    "RecipientAccountField",
}

# 钉钉明细（TableField）内部不允许的子控件类型
TABLE_FIELD_UNSUPPORTED_CHILDREN = {
    "TableField",
    "DDMultiSelectField",
    "DDPhotoField",
}

# 钉钉明细最多 100 行，序列化后的 value 不能超过 65535 字符
TABLE_FIELD_MAX_ROWS = 100
TABLE_FIELD_MAX_VALUE_CHARS = 65535

IMAGE_CONTENT_TYPES = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".gif": "image/gif",
    ".bmp": "image/bmp",
}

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
    user_id: str = "",
    process_codes: list[str] | None = None,
    days: int = 0,
) -> dict[str, Any]:
    """只允许已登录的 Agent 会话查询绑定账号的待审批，默认自动发现模板。"""
    from config import DINGTALK_PENDING_DAYS, DINGTALK_QUERY_TIMEOUT
    # 直接调用审批接口也要核对当前会话的绑定身份，不能用调用方传入的用户编号切换账号。
    from monitor_class.tasks.task_service import identity
    from monitor_class.tasks.approval_provider import ApprovalProvider
    from tool_runtime import current_session

    session = current_session.get()
    try:
        owner = identity(session)
        uid = owner[1]
        if not uid or (user_id.strip() and user_id.strip() != uid):
            raise PermissionError("只允许查询已绑定的本人审批")
        codes = [code.strip() for code in (process_codes or []) if code.strip()]
        provider = ApprovalProvider(
            uid, codes, days or DINGTALK_PENDING_DAYS, DINGTALK_QUERY_TIMEOUT,
            auto_expand=not days,
        )
        items, coverage = await provider.run()
        if identity(session) != owner:
            raise PermissionError("绑定已变化，请重新查询")
    except (ValueError, PermissionError) as exc:
        return {"success": False, "error": str(exc)}
    return {
        "success": coverage["success"], "complete": coverage["complete"],
        "items": items, "count": len(items), "coverage": coverage,
        "scope": {"userId": uid, "processCodes": codes, "days": coverage["days"]},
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
        "bizType": props.get("bizType") or "",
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


# ==================== 通用表单：套件识别 / 值处理 / 提交流程 ====================

def iter_controls(controls: Any) -> Any:
    """递归遍历控件及其 children。"""
    for control in controls or []:
        if not isinstance(control, dict):
            continue

        yield control

        children = control.get("children")
        if isinstance(children, list):
            yield from iter_controls(children)


def get_biz_type(control: dict[str, Any]) -> str:
    """读取控件的 bizType，兼容带 raw 的 schema。"""
    biz_type = str(control.get("bizType") or "").strip()

    if biz_type:
        return biz_type

    raw = control.get("raw")
    if isinstance(raw, dict):
        props = raw.get("props")
        if isinstance(props, dict):
            return str(props.get("bizType") or "").strip()

    return ""


def is_attendance_suite(control: dict[str, Any]) -> bool:
    """判断是否为钉钉假勤套件（补卡 / 请假 / 外出 / 加班等）。"""
    component = control.get("componentName") or ""

    if component == "DDHolidayField":
        return True

    if component == "DDBizSuite":
        return get_biz_type(control).startswith("attendance.")

    return False


def analyze_suite_controls(
    controls: list[dict[str, Any]],
) -> dict[str, Any]:
    """找出会导致通用接口无法可靠提交的套件控件。"""
    suite_types: list[str] = []
    reasons: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    blocked = False

    for control in iter_controls(controls):
        component = control.get("componentName") or ""

        if component not in SUITE_COMPONENTS:
            continue

        label = str(control.get("label") or "").strip() or component
        biz_type = get_biz_type(control)

        if is_attendance_suite(control):
            blocked = True
            suite_types.append(biz_type or component)
            reasons.append(
                {
                    "control": label,
                    "componentName": component,
                    "bizType": biz_type,
                    "reason": (
                        "该表单包含钉钉假勤套件控件（补卡/请假/外出/加班等）；"
                        "通用“发起审批实例”接口不支持按普通字段提交"
                    ),
                }
            )
            continue

        required_children = [
            child
            for child in iter_controls(control.get("children") or [])
            if child.get("required")
        ]

        if control.get("required") or required_children:
            blocked = True
            suite_types.append(biz_type or component)
            reasons.append(
                {
                    "control": label,
                    "componentName": component,
                    "bizType": biz_type,
                    "reason": (
                        "该套件控件或其子控件为必填；"
                        "通用接口没有对应的稳定提交格式"
                    ),
                }
            )
        else:
            skipped.append(
                {
                    "control": label,
                    "componentName": component,
                    "bizType": biz_type,
                    "reason": "该套件为选填，提交时会跳过",
                }
            )

    return {
        "blocked": blocked,
        "suiteTypes": sorted(set(suite_types)),
        "reasons": reasons,
        "skipped": skipped,
    }


def analyze_table_field_support(
    controls: list[dict[str, Any]],
) -> dict[str, Any]:
    """检查明细控件（TableField）是否包含钉钉不允许嵌套的子控件。"""
    reasons: list[dict[str, Any]] = []
    blocked = False
    table_count = 0

    for control in controls or []:
        if not isinstance(control, dict):
            continue

        if (control.get("componentName") or "") != "TableField":
            continue

        table_count += 1
        table_label = str(control.get("label") or "").strip() or "TableField"

        for child in control.get("children") or []:
            if not isinstance(child, dict):
                continue

            child_component = child.get("componentName") or ""

            if child_component == "TextNote":
                continue

            if child_component == "TableField":
                blocked = True
                reasons.append({
                    "control": table_label,
                    "componentName": "TableField",
                    "reason": "钉钉明细控件不支持嵌套明细（TableField）",
                })
                continue

            if child_component in ("DDMultiSelectField", "DDPhotoField"):
                blocked = True
                reasons.append({
                    "control": table_label,
                    "componentName": "TableField",
                    "childComponent": child_component,
                    "reason": (
                        f"钉钉明细控件不支持子控件类型 {child_component}，"
                        "通用接口不能自动提交"
                    ),
                })
                continue

            if child_component in SUITE_COMPONENTS:
                blocked = True
                reasons.append({
                    "control": table_label,
                    "componentName": "TableField",
                    "childComponent": child_component,
                    "reason": (
                        "钉钉明细控件包含业务/假勤套件子控件 "
                        f"{child_component}，通用接口不能自动提交"
                    ),
                })

    return {
        "blocked": blocked,
        "reasons": reasons,
        "tableCount": table_count,
    }


def collect_value_hints(
    controls: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """收集需要用户额外提供值的控件提示，不做拦截。"""
    hints: list[dict[str, Any]] = []

    for control in iter_controls(controls):
        component = control.get("componentName") or ""
        label = str(control.get("label") or "").strip() or component
        required = bool(control.get("required"))

        if component == "TableField":
            child_hints: list[dict[str, Any]] = []

            for child in control.get("children") or []:
                if not isinstance(child, dict):
                    continue

                child_component = child.get("componentName") or ""

                if child_component == "TextNote":
                    continue

                child_hints.append({
                    "label": child.get("label") or "",
                    "componentName": child_component,
                    "required": bool(child.get("required")),
                })

            hints.append(
                {
                    "control": label,
                    "componentName": component,
                    "required": required,
                    "hint": (
                        "明细需传对象数组：form_values[\"明细\"] = "
                        "[{子控件label: 值, ...}, ...]；"
                        "日期区间可传 {\"开始时间\":\"yyyy-MM-dd\","
                        "\"结束时间\":\"yyyy-MM-dd\"} 或 [\"起\",\"止\"]；"
                        "附件用附件对象或 [\"@attach:会话文件名\"]"
                    ),
                    "children": child_hints,
                }
            )
            continue

        if component == "DDPhotoField":
            hints.append(
                {
                    "control": label,
                    "componentName": component,
                    "required": required,
                    "hint": (
                        "需要公网图片 URL、钉钉 media_id，"
                        "或在 form_values 中使用 [\"@file:文件名\"]"
                    ),
                }
            )
            continue

        if component == "DDAttachment":
            hints.append(
                {
                    "control": label,
                    "componentName": component,
                    "required": required,
                    "hint": (
                        "需要在 form_values 中提供钉钉附件对象，"
                        "例如 [{spaceId, fileName, fileSize, "
                        "fileType, fileId}]；也可以使用 "
                        "[\"@attach:会话附件文件名\"] 让 Agent "
                        "上传到审批钉盘；没有文件对象时请到"
                        "钉钉客户端提交"
                    ),
                }
            )
            continue

        if component in (
            "TimeAndLocationField",
            "CRMCustomerField",
            "CalculateField",
        ):
            hints.append(
                {
                    "control": label,
                    "componentName": component,
                    "required": required,
                    "hint": "该控件没有统一输入格式，需要用户手动提供正确值",
                }
            )

    return hints


def attach_submission_support(entry: dict[str, Any]) -> None:
    """在查找结果中标记该表单能否通过通用接口自动提交。"""
    schema = entry.get("schema")

    if not isinstance(schema, dict) or not schema.get("success"):
        entry["submissionSupport"] = {
            "mode": "unknown",
            "autoSubmit": False,
            "suiteTypes": [],
            "reasons": [
                {
                    "reason": entry.get("schemaError")
                    or "schema 获取失败，无法判断提交方式"
                }
            ],
            "valueHints": [],
            "skippedControls": [],
            "clientUrl": entry.get("url") or "",
        }
        return

    controls = schema.get("controls") or []
    suite_info = analyze_suite_controls(controls)
    table_info = analyze_table_field_support(controls)
    value_hints = collect_value_hints(controls)

    suite_blocked = bool(suite_info["blocked"])
    table_blocked = bool(table_info["blocked"])
    blocked = suite_blocked or table_blocked

    if suite_blocked:
        mode = "unsupported_suite"
    elif table_blocked:
        mode = "unsupported_table"
    else:
        mode = "general"

    suite_types = list(suite_info["suiteTypes"])

    if table_blocked:
        suite_types.append("TableField")

    entry["submissionSupport"] = {
        "mode": mode,
        "autoSubmit": not blocked,
        "suiteTypes": suite_types,
        "reasons": suite_info["reasons"] + table_info["reasons"],
        "valueHints": value_hints,
        "skippedControls": suite_info["skipped"],
        "clientUrl": entry.get("url") or "",
    }


async def _list_templates_for_find(
    user_id: str = "",
    max_results: int = 100,
) -> list[dict[str, Any]]:
    """复用现有模板列表工具；user_id 留空表示查询企业全部。"""
    result = await dingtalk_list_user_visible_approval_templates(
        user_id=user_id,
        max_results=max_results,
        next_token=0,
        include_raw=False,
    )

    items = result.get("items") or []

    return [
        item for item in items
        if isinstance(item, dict)
    ]


_template_url_cache: dict[str, str] = {}


async def find_template_url(process_code: str) -> str:
    """按 processCode 找到审批模板的客户端地址；失败时返回空字符串。"""
    process_code = process_code.strip()

    if not process_code:
        return ""

    if process_code in _template_url_cache:
        return _template_url_cache[process_code]

    try:
        items = await _list_templates_for_find()
    except Exception:  # noqa: BLE001
        return ""

    for item in items:
        if str(item.get("processCode") or "") == process_code:
            url = str(item.get("url") or "")
            _template_url_cache[process_code] = url
            return url

    _template_url_cache[process_code] = ""
    return ""


async def forecast_form(
    process_code: str,
    originator_user_id: str,
    dept_id: int,
    component_values: list[dict[str, Any]],
) -> dict[str, Any]:
    """调用流程预测接口，返回流程节点信息（只读，不会创建实例）。"""
    data = await dingtalk_request(
        "POST",
        FORECAST_PATH,
        json={
            "processCode": process_code,
            "deptId": int(dept_id),
            "userId": originator_user_id,
            "formComponentValues": component_values,
        },
    )

    result = data.get("result")

    if not isinstance(result, dict):
        raise RuntimeError(f"流程预测返回格式异常：{data}")

    return result


def extract_target_select_nodes(
    forecast_result: dict[str, Any],
) -> list[dict[str, Any]]:
    """从流程预测结果中提取“必填的自选审批人/抄送人”节点。"""
    rules = (
        forecast_result.get("workflowActivityRules")
        or forecast_result.get("workflowActivityRuleVOs")
        or []
    )

    nodes: list[dict[str, Any]] = []

    for rule in rules:
        if not isinstance(rule, dict):
            continue

        is_target_select = bool(
            rule.get("isTargetSelect") or rule.get("targetSelect")
        )
        actor = rule.get("workflowActor") or {}

        if not is_target_select or not isinstance(actor, dict):
            continue

        if not bool(actor.get("required")):
            continue

        actor_key = str(actor.get("actorKey") or "").strip()

        if not actor_key:
            continue

        nodes.append(
            {
                "activityId": rule.get("activityId") or "",
                "activityName": rule.get("activityName") or "",
                "actorType": actor.get("actorType") or "approver",
                "actorKey": actor_key,
                "required": True,
            }
        )

    return nodes


def normalize_target_select_actioners(
    raw: list[dict[str, Any]] | None,
) -> list[dict[str, Any]]:
    """把 target_select_actioners 归一化成钉钉接口要求的形状。"""
    merged: dict[str, list[str]] = {}

    for item in raw or []:
        if not isinstance(item, dict):
            continue

        actioner_key = str(item.get("actionerKey") or "").strip()

        if not actioner_key:
            continue

        raw_user_ids = (
            item.get("actionerUserIds")
            or item.get("actionerStaffIds")
            or []
        )

        if isinstance(raw_user_ids, str):
            user_ids = [
                part.strip()
                for part in raw_user_ids.replace("，", ",").split(",")
                if part.strip()
            ]
        elif isinstance(raw_user_ids, (list, tuple)):
            user_ids = [
                str(user_id).strip()
                for user_id in raw_user_ids
                if str(user_id).strip()
            ]
        else:
            user_ids = []

        if not user_ids:
            continue

        bucket = merged.setdefault(actioner_key, [])

        for user_id in user_ids:
            if user_id not in bucket:
                bucket.append(user_id)

    return [
        {"actionerKey": actioner_key, "actionerUserIds": user_ids}
        for actioner_key, user_ids in merged.items()
    ]


def java_pattern_to_strftime(pattern: str) -> str:
    """把钉钉的 Java 日期模式转成 Python strftime 模式。"""
    mapping = (
        ("yyyy", "%Y"),
        ("MM", "%m"),
        ("dd", "%d"),
        ("HH", "%H"),
        ("mm", "%M"),
        ("ss", "%S"),
    )

    result = pattern

    for source, target in mapping:
        result = result.replace(source, target)

    return result


def parse_to_datetime(value: Any) -> datetime:
    """把时间戳或日期字符串解析成带中国时区的 datetime。"""
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=CHINA_TZ)

    if isinstance(value, (int, float)):
        timestamp = float(value)

        if timestamp < 10_000_000_000:
            timestamp *= 1000

        return datetime.fromtimestamp(timestamp / 1000, tz=CHINA_TZ)

    text = str(value).strip()

    if text.isdigit():
        timestamp = int(text)

        if timestamp < 10_000_000_000:
            timestamp *= 1000

        return datetime.fromtimestamp(timestamp / 1000, tz=CHINA_TZ)

    for fmt in DATETIME_FORMATS:
        try:
            return datetime.strptime(text, fmt).replace(tzinfo=CHINA_TZ)
        except ValueError:
            continue

    raise ValueError(f"无法识别的时间格式：{text}")


def format_date_value(
    control: dict[str, Any],
    value: Any,
    default_format: str | None = None,
) -> str:
    """按控件的 format 生成日期字符串；未配置 format 时可用默认格式。"""
    parsed = parse_to_datetime(value)

    pattern = str(control.get("format") or "").strip()

    if not pattern:
        if default_format:
            pattern = default_format
        else:
            unit = str(control.get("unit") or "").strip()
            pattern = (
                "yyyy-MM-dd"
                if unit in ("天", "day")
                else "yyyy-MM-dd HH:mm"
            )

    return parsed.strftime(java_pattern_to_strftime(pattern))


def autofill_value(control: dict[str, Any], now: datetime) -> Any:
    """按控件类型生成一个用于联调的测试值；无法自动填充时返回 None。"""
    component = control.get("componentName") or ""
    options = [str(option) for option in control.get("options") or []]

    if component in ("TextField", "TextareaField"):
        return "自动化测试内容"

    if component == "PhoneField":
        return "13800138000"

    if component in ("NumberField", "MoneyField", "StarRatingField"):
        return "1"

    if component == "DDSelectField":
        return options[0] if options else None

    if component == "DDMultiSelectField":
        return [options[0]] if options else None

    if component == "DDDateField":
        return now

    return None


def serialize_value(control: dict[str, Any], value: Any) -> str | None:
    """按控件类型把 Python 值序列化成钉钉要求的字符串。"""
    component = control.get("componentName") or ""
    options = [str(option) for option in control.get("options") or []]

    if component in (
        "TextField",
        "TextareaField",
        "PhoneField",
        "NumberField",
        "MoneyField",
        "StarRatingField",
    ):
        return str(value)

    if component == "DDSelectField":
        text = str(value)

        if options and text not in options:
            raise ValueError(
                "单选值不合法，应为：" + " / ".join(options)
            )

        return text

    if component == "DDMultiSelectField":
        items = value if isinstance(value, (list, tuple)) else [value]
        items = [str(item) for item in items]

        if options:
            invalid = [item for item in items if item not in options]

            if invalid:
                raise ValueError(
                    "多选值不合法：" + " / ".join(invalid)
                    + "；可选：" + " / ".join(options)
                )

        return json.dumps(items, ensure_ascii=False)

    if component == "DDDateField":
        return format_date_value(control, value)

    if component == "DDDateRangeField":
        return _serialize_date_range_value(control, value)

    if component == "TableField":
        serialized, _ = serialize_table_field(control, value)
        return serialized

    if component in (
        "DDPhotoField",
        "AddressField",
        "InnerContactField",
        "DepartmentField",
        "RelateField",
        "FormRelateField",
    ):
        items = value if isinstance(value, (list, tuple)) else [value]
        return json.dumps(
            [str(item) for item in items],
            ensure_ascii=False,
        )

    if component == "DDAttachment":
        items = value if isinstance(value, (list, tuple)) else [value]
        return json.dumps(items, ensure_ascii=False)

    if component in SUITE_COMPONENTS:
        return None

    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)

    return str(value)


def analyze_controls(
    controls: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """把顶层控件拆成普通字段和套件控件。"""
    fields: list[dict[str, Any]] = []
    unsupported: list[dict[str, Any]] = []

    for control in controls or []:
        component = control.get("componentName") or ""

        if component == "TextNote":
            continue

        if component in SUITE_COMPONENTS:
            unsupported.append(control)
            continue

        fields.append(control)

    return fields, unsupported


def _label_parts(control: dict[str, Any]) -> list[str]:
    """解析形如 '["开始时间","结束时间"]' 的控件 label 分段名称。"""
    label = str(control.get("label") or "").strip()

    if not (label.startswith("[") and label.endswith("]")):
        return []

    try:
        parts = json.loads(label)
    except json.JSONDecodeError:
        return []

    if not isinstance(parts, list):
        return []

    return [
        str(part).strip()
        for part in parts
        if str(part).strip()
    ]


def _candidate_keys_and_parts(
    control: dict[str, Any],
) -> tuple[list[str], list[str]]:
    """返回控件可用的匹配键（label/id/bizAlias/常见拼接写法）和 label 分段。"""
    candidates: list[str] = []

    def add(raw: Any) -> None:
        if raw is None:
            return
        text = str(raw).strip()
        if text and text not in candidates:
            candidates.append(text)

    add(control.get("label"))
    add(control.get("id"))
    add(control.get("bizAlias"))

    parts = _label_parts(control)

    if len(parts) >= 2:
        for separator in (" / ", "~", "～", " - ", "-", "至", "到", "/"):
            add(separator.join(parts))

    return candidates, parts


def _provided_value_for(
    control: dict[str, Any],
    provided: dict[str, Any],
) -> tuple[Any, bool]:
    """按 label / id / bizAlias / 友好显示名匹配用户提供的值。"""
    candidates, parts = _candidate_keys_and_parts(control)

    for key in candidates:
        if key in provided:
            return provided[key], True

    # 日期区间等分段控件允许把各段作为独立 key 提供。
    if len(parts) >= 2 and all(part in provided for part in parts):
        return [provided[part] for part in parts], True

    return None, False


def _serialize_date_range_value(
    control: dict[str, Any],
    value: Any,
) -> str:
    """把日期区间值序列化为钉钉要求的 JSON 数组字符串（yyyy-MM-dd）。"""
    parts = _label_parts(control)
    items: list[Any] | None = None

    if isinstance(value, dict):
        if len(parts) >= 2 and all(part in value for part in parts):
            items = [value[part] for part in parts]
        else:
            available = " / ".join(parts) if parts else "开始时间 / 结束时间"
            raise ValueError(
                f"时间区间需要两个时间值，可用键：{available}"
            )
    elif isinstance(value, str):
        text = value.strip()
        parsed = None

        if text.startswith("["):
            try:
                parsed = json.loads(text)
            except json.JSONDecodeError:
                parsed = None

        if isinstance(parsed, list):
            items = parsed
        else:
            split_items = re.split(
                r"\s*(?:~|～|至|到|,|，)\s*",
                text,
            )
            items = split_items if len(split_items) == 2 else [text, text]
    elif isinstance(value, (list, tuple)):
        items = list(value)
    else:
        # 兼容旧行为：单个时间值视为起止相同的时间区间。
        items = [value, value]

    if items is None or len(items) != 2:
        raise ValueError("时间区间需要两个时间值")

    return json.dumps(
        [
            format_date_value(
                control,
                item,
                default_format="yyyy-MM-dd",
            )
            for item in items
        ],
        ensure_ascii=False,
    )


def _serialize_attachment_value(
    control: dict[str, Any],
    value: Any,
) -> str:
    """把明细内的附件子控件序列化为钉钉附件对象数组字符串。"""
    items = value if isinstance(value, (list, tuple)) else [value]
    normalized: list[dict[str, Any]] = []

    for item in items:
        if not isinstance(item, dict):
            raise ValueError(
                "DDAttachment 需要附件对象（含 spaceId/fileId 等字段），"
                "或先使用 [\"@attach:会话附件文件名\"]"
            )
        normalized.append(item)

    return json.dumps(normalized, ensure_ascii=False)


def _is_preformatted_table_payload(value: Any) -> bool:
    """判断是否已经是钉钉要求的二维 [{name, value}, ...] 结构。"""
    if not isinstance(value, list) or not value:
        return False

    for row in value:
        if not isinstance(row, list) or not row:
            return False

        for item in row:
            if not isinstance(item, dict):
                return False
            if set(item.keys()) != {"name", "value"}:
                return False
            if not str(item.get("name") or "").strip():
                return False

    return True


def serialize_table_field(
    control: dict[str, Any],
    value: Any,
) -> tuple[str | None, list[dict[str, Any]]]:
    """把 TableField（明细）的输入组装成钉钉二维数组 JSON 字符串。

    支持输入：
        - 对象数组：[{"开始时间": "2026-12-21", "主要工作内容": "测试"}]
        - 单个对象：{"主要工作内容": "测试"}
        - JSON 字符串：上述对象的 JSON，或已符合钉钉格式的二维数组
    """
    label = str(control.get("label") or "").strip() or "TableField"
    component = control.get("componentName") or "TableField"
    problems: list[dict[str, Any]] = []

    def problem(reason: str, row: int | None = None) -> None:
        item: dict[str, Any] = {
            "control": label,
            "componentName": component,
            "reason": reason,
        }
        if row is not None:
            item["row"] = row
        problems.append(item)

    raw_rows = value

    if isinstance(raw_rows, str):
        text = raw_rows.strip()

        if not text:
            return None, []

        try:
            parsed = json.loads(text)
        except Exception as exc:  # noqa: BLE001
            problem(f"明细值不是合法的 JSON：{exc}")
            return None, problems

        if _is_preformatted_table_payload(parsed):
            if len(parsed) > TABLE_FIELD_MAX_ROWS:
                problem(f"明细最多支持 {TABLE_FIELD_MAX_ROWS} 行")
                return None, problems

            serialized = json.dumps(parsed, ensure_ascii=False)
            if len(serialized) > TABLE_FIELD_MAX_VALUE_CHARS:
                problem(
                    "明细内容超过钉钉 "
                    f"{TABLE_FIELD_MAX_VALUE_CHARS} 字符长度限制"
                )
                return None, problems

            return serialized, []

        raw_rows = parsed

    if isinstance(raw_rows, dict):
        raw_rows = [raw_rows]

    if not isinstance(raw_rows, (list, tuple)):
        problem("明细需要是对象数组，每个元素是一行字段字典")
        return None, problems

    rows = list(raw_rows)

    if not rows:
        if control.get("required"):
            problem("明细为必填项，至少需要填写一行")
            return None, problems
        return None, []

    if len(rows) > TABLE_FIELD_MAX_ROWS:
        problem(f"明细最多支持 {TABLE_FIELD_MAX_ROWS} 行")
        return None, problems

    children = [
        child
        for child in (control.get("children") or [])
        if isinstance(child, dict)
        and (child.get("componentName") or "") != "TextNote"
    ]

    if not children:
        problem("明细控件缺少子控件定义，无法组装")
        return None, problems

    known_keys: set[str] = set()
    child_infos: list[tuple[dict[str, Any], list[str]]] = []

    for child in children:
        candidates, parts = _candidate_keys_and_parts(child)
        known_keys.update(candidates)
        known_keys.update(parts)
        child_infos.append((child, parts))

    child_labels = [
        str(child.get("label") or "").strip()
        or str(child.get("componentName") or "")
        for child in children
    ]

    serialized_rows: list[list[dict[str, str]]] = []

    for row_index, row in enumerate(rows, start=1):
        if not isinstance(row, dict):
            problem(f"明细第 {row_index} 行必须是字段字典", row_index)
            continue

        unknown = [
            str(key)
            for key in row.keys()
            if str(key) not in known_keys
        ]

        if unknown:
            problem(
                f"明细第 {row_index} 行存在未识别的字段："
                + "、".join(unknown)
                + "；可用字段："
                + "、".join(child_labels),
                row_index,
            )

        row_items: list[dict[str, str]] = []

        for child, child_parts in child_infos:
            child_component = child.get("componentName") or ""
            child_label = (
                str(child.get("label") or "").strip()
                or child_component
            )
            child_required = bool(child.get("required"))

            raw_value, found = _provided_value_for(child, row)

            if not found and child_parts and any(
                part in row for part in child_parts
            ):
                problem(
                    f"明细第 {row_index} 行字段「{child_label}」缺少完整的起止值"
                    f"（需要：{'、'.join(child_parts)}）",
                    row_index,
                )
                continue

            if not found or raw_value in (None, "", [], {}):
                if child_required:
                    problem(
                        f"明细第 {row_index} 行缺少必填字段「{child_label}」",
                        row_index,
                    )
                continue

            if child_component in TABLE_FIELD_UNSUPPORTED_CHILDREN:
                problem(
                    f"明细第 {row_index} 行字段「{child_label}」的控件类型 "
                    f"{child_component} 不支持放在明细中",
                    row_index,
                )
                continue

            if child_component in SUITE_COMPONENTS:
                problem(
                    f"明细第 {row_index} 行字段「{child_label}」包含"
                    f"业务/假勤套件控件 {child_component}，不支持自动提交",
                    row_index,
                )
                continue

            try:
                if child_component == "DDDateRangeField":
                    serialized = _serialize_date_range_value(
                        child,
                        raw_value,
                    )
                elif child_component == "DDAttachment":
                    serialized = _serialize_attachment_value(
                        child,
                        raw_value,
                    )
                else:
                    serialized = serialize_value(child, raw_value)
            except Exception as exc:  # noqa: BLE001
                problem(
                    f"明细第 {row_index} 行字段「{child_label}」"
                    f"值格式转换失败：{exc}",
                    row_index,
                )
                continue

            if serialized is None:
                if child_required:
                    problem(
                        f"明细第 {row_index} 行字段「{child_label}」"
                        f"控件类型 {child_component} 暂不支持自动提交",
                        row_index,
                    )
                continue

            row_items.append({
                "name": child_label,
                "value": serialized,
            })

        if not row_items:
            if not unknown:
                problem(
                    f"明细第 {row_index} 行没有有效的字段值",
                    row_index,
                )
            continue

        serialized_rows.append(row_items)

    if problems:
        return None, problems

    if not serialized_rows:
        problem("明细没有有效的字段值")
        return None, problems

    serialized = json.dumps(serialized_rows, ensure_ascii=False)

    if len(serialized) > TABLE_FIELD_MAX_VALUE_CHARS:
        problem(
            "明细内容超过钉钉 "
            f"{TABLE_FIELD_MAX_VALUE_CHARS} 字符长度限制"
        )
        return None, problems

    return serialized, []


def build_component_values(
    fields: list[dict[str, Any]],
    provided: dict[str, Any],
    auto_fill_missing: bool,
    now: datetime,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """根据控件定义和 form_values 组装 formComponentValues。"""
    component_values: list[dict[str, Any]] = []
    problems: list[dict[str, Any]] = []

    for control in fields:
        component = control.get("componentName") or ""
        label = str(control.get("label") or "").strip()
        required = bool(control.get("required"))

        value, has_value = _provided_value_for(control, provided)

        if not has_value or value in (None, "", [], {}):
            value = None

        if value is None and auto_fill_missing:
            value = autofill_value(control, now)

        if value is None:
            if required:
                problems.append(
                    {
                        "control": label or component,
                        "componentName": component,
                        "reason": (
                            "缺少必填值，且该控件不支持自动填充，"
                            "请在 form_values 中提供"
                        ),
                    }
                )
            continue

        if component == "TableField":
            serialized, table_problems = serialize_table_field(
                control,
                value,
            )

            if table_problems:
                problems.extend(table_problems)

            if serialized is None:
                continue

            component_values.append({
                "name": label,
                "value": serialized,
            })
            continue

        try:
            serialized = serialize_value(control, value)
        except Exception as exc:  # noqa: BLE001
            problems.append(
                {
                    "control": label or component,
                    "componentName": component,
                    "reason": f"值格式转换失败：{exc}",
                }
            )
            continue

        if serialized is None:
            if required:
                problems.append(
                    {
                        "control": label or component,
                        "componentName": component,
                        "reason": f"控件类型 {component} 暂不支持自动提交",
                    }
                )
            continue

        component_values.append(
            {"name": label, "value": serialized}
        )

    return component_values, problems


async def upload_local_image(file_path: str) -> str:
    """上传本地图片到钉钉 media，返回 DDPhotoField 可用的 media_id。"""
    path = Path(file_path).expanduser()

    if not path.is_file():
        raise RuntimeError(f"文件不存在：{path}")

    content_type = IMAGE_CONTENT_TYPES.get(path.suffix.lower())

    if not content_type:
        raise RuntimeError(
            "仅支持 jpg/jpeg/png/gif/bmp 图片：" + path.name
        )

    if path.stat().st_size > 20 * 1024 * 1024:
        raise RuntimeError(f"图片不能超过 20MB：{path}")

    access_token = await get_access_token()

    async with httpx.AsyncClient(timeout=60) as client:
        response = await client.post(
            f"{DINGTALK_OAPI_BASE}/media/upload",
            params={"access_token": access_token, "type": "image"},
            files={
                "media": (
                    path.name,
                    path.read_bytes(),
                    content_type,
                )
            },
        )

    if response.status_code != 200:
        raise RuntimeError(
            f"图片上传失败：HTTP {response.status_code}, "
            f"{response.text[:500]}"
        )

    data = response.json()

    if data.get("errcode") not in (0, None):
        raise RuntimeError(
            f"图片上传失败：errcode={data.get('errcode')}, "
            f"errmsg={data.get('errmsg')}"
        )

    media_id = data.get("media_id")

    if not media_id:
        raise RuntimeError(f"图片上传未返回 media_id：{data}")

    return str(media_id)


async def get_approval_attachment_space_id(user_id: str) -> str:
    """获取审批钉盘 spaceId，同时授予用户上传权限。"""
    data = await dingtalk_request(
        "POST",
        APPROVAL_ATTACHMENT_SPACE_PATH,
        json={"userId": user_id},
    )

    result = data.get("result")

    if not isinstance(result, dict):
        result = data

    space_id = result.get("spaceId")

    if not space_id:
        raise RuntimeError(f"钉钉未返回审批钉盘 spaceId：{data}")

    return str(space_id)


async def get_user_union_id(user_id: str) -> str:
    """通过通讯录接口获取用户 unionId，存储上传接口需要。"""
    data = await dingtalk_topapi_request(
        "/topapi/v2/user/get",
        {
            "userid": user_id,
            "language": "zh_CN",
        },
    )

    user = data.get("result")

    if not isinstance(user, dict):
        raise RuntimeError(f"钉钉未返回用户详情：{data}")

    union_id = user.get("unionid") or user.get("unionId")

    if not union_id:
        raise RuntimeError(f"钉钉用户 {user_id} 没有 unionid")

    return str(union_id)


async def upload_approval_attachment(
    user_id: str,
    file_path: str,
    parent_id: str = "0",
) -> dict[str, Any]:
    """上传本地文件到审批钉盘，返回 DDAttachment 需要的文件对象。

    流程：
        1. 获取审批钉盘 spaceId；
        2. 获取操作人 unionId；
        3. 获取文件上传信息（uploadKey + OSS 签名地址）；
        4. PUT 文件字节到签名地址；
        5. 提交文件，拿 fileId；
        6. 返回 {spaceId, fileName, fileSize, fileType, fileId}。
    """
    path = Path(file_path).expanduser()

    if not path.is_file():
        raise RuntimeError(f"附件不存在：{path}")

    size = path.stat().st_size

    if size <= 0:
        raise RuntimeError(f"附件为空：{path.name}")

    name = path.name
    suffix = path.suffix.lower().lstrip(".") or "file"

    space_id = await get_approval_attachment_space_id(user_id)
    union_id = await get_user_union_id(user_id)

    upload_data = await dingtalk_request(
        "POST",
        STORAGE_UPLOAD_INFO_PATH.format(space_id=space_id),
        params={"unionId": union_id},
        json={
            "protocol": "HEADER_SIGNATURE",
            "multipart": False,
            "option": {
                "storageDriver": "DINGTALK",
                "preCheckParam": {
                    "size": size,
                    "name": name,
                    "parentId": parent_id,
                },
            },
        },
    )

    info = upload_data.get("result")

    if not isinstance(info, dict):
        info = upload_data

    upload_key = info.get("uploadKey")
    signature = info.get("headerSignatureInfo")

    if not upload_key and upload_data.get("uploadKey"):
        upload_key = upload_data["uploadKey"]

    if (
        not signature
        and isinstance(
            upload_data.get("headerSignatureInfo"),
            dict,
        )
    ):
        signature = upload_data["headerSignatureInfo"]

    if not upload_key:
        raise RuntimeError(f"钉钉未返回 uploadKey：{upload_data}")

    if not isinstance(signature, dict):
        raise RuntimeError(
            f"钉钉未返回 headerSignatureInfo：{upload_data}"
        )

    resource_urls = signature.get("resourceUrls") or []
    headers = signature.get("headers") or {}

    if not isinstance(resource_urls, list) or not resource_urls:
        raise RuntimeError(
            f"钉钉未返回文件上传地址：{upload_data}"
        )

    if not isinstance(headers, dict):
        raise RuntimeError(
            f"钉钉返回的上传 headers 格式异常：{upload_data}"
        )

    upload_headers = {
        str(key): str(value)
        for key, value in headers.items()
        if str(key).lower() != "content-type"
    }

    # 官方示例要求 Content-Type 必须为空，否则 OSS 签名校验可能失败。
    upload_headers["content-type"] = ""

    upload_url = str(resource_urls[0])

    async with httpx.AsyncClient(
        timeout=120,
        follow_redirects=True,
    ) as client:
        response = await client.put(
            upload_url,
            content=path.read_bytes(),
            headers=upload_headers,
        )

    if response.status_code >= 300:
        raise RuntimeError(
            "附件上传到钉钉存储失败："
            f"HTTP {response.status_code}, "
            f"{response.text[:500]}"
        )

    commit_data = await dingtalk_request(
        "POST",
        STORAGE_COMMIT_PATH.format(space_id=space_id),
        params={"unionId": union_id},
        json={
            "uploadKey": upload_key,
            "name": name,
            "parentId": parent_id,
            "option": {
                "size": size,
                "conflictStrategy": "AUTO_RENAME",
            },
        },
    )

    result = commit_data.get("result")

    if not isinstance(result, dict):
        result = {}

    dentry = commit_data.get("dentry")

    if not isinstance(dentry, dict):
        dentry = result.get("dentry")

    if not isinstance(dentry, dict):
        dentry = result or commit_data

    file_id = (
        dentry.get("fileId")
        or dentry.get("id")
        or dentry.get("uuid")
    )

    if not file_id:
        raise RuntimeError(
            f"钉钉未返回附件 fileId：{commit_data}"
        )

    return {
        "spaceId": str(space_id),
        "fileName": name,
        "fileSize": str(size),
        "fileType": suffix,
        "fileId": str(file_id),
    }


# ==================== 对外工具：按名称查找通用表单 ====================

@mcp.tool()
async def dingtalk_find_approval_form_by_name(
    form_name: str,
    exact_match: bool = False,
    user_id: str = "",
    max_results: int = 100,
    include_raw: bool = False,
) -> dict[str, Any]:
    """按名称查询企业审批表单，返回模板、schema 和提交能力。

    user_id 留空时查询企业全部表单。
    """
    target = form_name.strip()

    if not target:
        raise ValueError("form_name 不能为空")

    templates = await _list_templates_for_find(
        user_id=user_id,
        max_results=max_results,
    )

    target_cf = target.casefold()
    exact_matches: list[dict[str, Any]] = []
    fuzzy_matches: list[dict[str, Any]] = []

    for item in templates:
        name = str(item.get("name") or "").strip()

        if not name:
            continue

        name_cf = name.casefold()

        if name_cf == target_cf:
            exact_matches.append(item)

        if target_cf in name_cf:
            fuzzy_matches.append(item)

    if exact_match:
        candidates = exact_matches
    else:
        candidates = exact_matches or fuzzy_matches

    if not candidates:
        return {
            "success": False,
            "found": False,
            "formName": target,
            "exactMatch": exact_match,
            "searchedCount": len(templates),
            "message": f"企业内未找到名称为“{target}”的审批表单",
            "availableNames": [
                item.get("name")
                for item in templates
                if item.get("name")
            ],
        }

    forms: list[dict[str, Any]] = []

    for candidate in candidates:
        process_code = str(candidate.get("processCode") or "").strip()
        entry: dict[str, Any] = dict(candidate)

        if not process_code:
            entry["schema"] = None
            entry["schemaError"] = (
                "模板缺少 processCode，无法获取 schema"
            )
            attach_submission_support(entry)
            forms.append(entry)
            continue

        try:
            entry["schema"] = await dingtalk_get_approval_form_schema(
                process_code=process_code,
                include_raw=include_raw,
            )
        except Exception as exc:  # noqa: BLE001
            entry["schema"] = None
            entry["schemaError"] = str(exc)

        attach_submission_support(entry)
        forms.append(entry)

    return {
        "success": True,
        "found": True,
        "formName": target,
        "exactMatch": exact_match,
        "matchCount": len(forms),
        "forms": forms,
    }


# ==================== 对外工具：提交通用表单 ====================

@mcp.tool()
async def dingtalk_submit_general_form(
    form_name: str,
    process_code: str,
    originator_user_id: str,
    dept_id: int,
    form_values: dict[str, Any] | None = None,
    schema: dict[str, Any] | None = None,
    auto_fill_missing: bool = False,
    confirmed: bool = False,
    target_select_actioners: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """通用表单自动提交。

    普通表单和附件对象（DDAttachment 的 form_values 对象）走通用流程；
    明细控件（TableField）支持传对象数组，每个元素是一行字段字典，
    例如 form_values["明细"] = [{"开始时间": "2026-12-21",
    "结束时间": "2026-12-22", "主要工作内容": "测试"}]；
    日期区间子控件可直接用开始/结束两个键，也支持传入
    ["2026-12-21", "2026-12-22"] 或 JSON 数组字符串。
    假勤/业务套件会被拦截并返回 reasons/clientUrl。
    """
    process_code = process_code.strip()
    originator_user_id = originator_user_id.strip()

    if not process_code:
        raise ValueError("process_code 不能为空")

    if not originator_user_id:
        raise ValueError("originator_user_id 不能为空")

    provided = dict(form_values or {})
    actioners = normalize_target_select_actioners(
        target_select_actioners
    )

    if not schema or not schema.get("controls"):
        schema = await dingtalk_get_approval_form_schema(
            process_code=process_code,
            include_raw=False,
        )

    controls = schema.get("controls") or []
    fields, unsupported = analyze_controls(controls)
    value_hints = collect_value_hints(controls)

    now = datetime.now(CHINA_TZ)

    component_values, value_problems = build_component_values(
        fields=fields,
        provided=provided,
        auto_fill_missing=auto_fill_missing,
        now=now,
    )

    suite_info = analyze_suite_controls(controls)

    if suite_info["blocked"]:
        client_url = await find_template_url(process_code)

        return {
            "success": False,
            "submitted": False,
            "stage": "unsupported_suite",
            "formName": form_name,
            "processCode": process_code,
            "suiteTypes": suite_info["suiteTypes"],
            "reasons": suite_info["reasons"],
            "valueHints": value_hints,
            "formComponentValues": component_values,
            "skippedControls": suite_info["skipped"],
            "clientUrl": client_url,
            "message": (
                "该表单包含钉钉业务/假勤套件控件，"
                "通用接口不能自动提交；请在钉钉客户端提交"
            ),
        }

    table_info = analyze_table_field_support(controls)

    if table_info["blocked"]:
        client_url = await find_template_url(process_code)

        return {
            "success": False,
            "submitted": False,
            "stage": "unsupported_table",
            "formName": form_name,
            "processCode": process_code,
            "suiteTypes": ["TableField"],
            "reasons": table_info["reasons"],
            "valueHints": value_hints,
            "formComponentValues": component_values,
            "skippedControls": suite_info["skipped"],
            "clientUrl": client_url,
            "message": (
                "该表单的明细控件包含不支持的子控件或嵌套结构，"
                "通用接口不能自动提交；请在钉钉客户端提交"
            ),
        }

    reasons: list[dict[str, Any]] = []
    skipped_controls: list[dict[str, Any]] = list(
        suite_info["skipped"]
    )

    for control in unsupported:
        component = control.get("componentName") or ""
        label = str(control.get("label") or "").strip() or component
        biz_type = get_biz_type(control)

        if not control.get("required"):
            skipped_controls.append(
                {
                    "control": label,
                    "componentName": component,
                    "bizType": biz_type,
                    "reason": "选填套件，已跳过",
                }
            )
            continue

        reasons.append(
            {
                "control": label,
                "componentName": component,
                "bizType": biz_type,
                "reason": (
                    "该表单存在必填的钉钉业务/假勤套件控件"
                    f"（{component}），公开的“发起审批实例”接口"
                    "不支持自动提交此类控件"
                ),
            }
        )

    reasons.extend(value_problems)

    if not component_values:
        reasons.append(
            {
                "control": "",
                "componentName": "",
                "bizType": "",
                "reason": (
                    "没有可提交的字段值；请在 form_values 中至少提供一个字段，"
                    "或设置 auto_fill_missing=True"
                ),
            }
        )

    if reasons:
        return {
            "success": False,
            "submitted": False,
            "stage": "precheck",
            "formName": form_name,
            "processCode": process_code,
            "reasons": reasons,
            "valueHints": value_hints,
            "formComponentValues": component_values,
            "skippedControls": skipped_controls,
            "message": "表单校验未通过，未提交到钉钉",
        }

    if not confirmed:
        return {
            "success": False,
            "submitted": False,
            "stage": "confirm",
            "formName": form_name,
            "processCode": process_code,
            "valueHints": value_hints,
            "formComponentValues": component_values,
            "skippedControls": skipped_controls,
            "message": (
                "预检通过，可提交；请确认后把 confirmed 设置为 true 再调用"
            ),
        }

    try:
        forecast_result = await forecast_form(
            process_code=process_code,
            originator_user_id=originator_user_id,
            dept_id=dept_id,
            component_values=component_values,
        )
    except Exception as exc:  # noqa: BLE001
        return {
            "success": False,
            "submitted": False,
            "stage": "forecast_api",
            "formName": form_name,
            "processCode": process_code,
            "valueHints": value_hints,
            "formComponentValues": component_values,
            "skippedControls": skipped_controls,
            "reason": str(exc),
            "message": "流程预测失败，未提交；请检查权限或稍后重试",
        }

    target_nodes = extract_target_select_nodes(forecast_result)
    provided_keys = {
        item["actionerKey"] for item in actioners
    }
    missing_nodes = [
        node for node in target_nodes
        if node["actorKey"] not in provided_keys
    ]

    if missing_nodes:
        return {
            "success": False,
            "submitted": False,
            "stage": "need_approvers",
            "formName": form_name,
            "processCode": process_code,
            "valueHints": value_hints,
            "formComponentValues": component_values,
            "skippedControls": skipped_controls,
            "targetSelectNodes": missing_nodes,
            "allTargetSelectNodes": target_nodes,
            "message": (
                "该表单需要选择审批人/抄送人，"
                "请提供 target_select_actioners 后重试"
            ),
        }

    valid_keys = {
        node["actorKey"] for node in target_nodes
    }
    actioners = [
        item for item in actioners
        if item["actionerKey"] in valid_keys
    ]

    payload: dict[str, Any] = {
        "processCode": process_code,
        "originatorUserId": originator_user_id,
        "deptId": int(dept_id),
        "formComponentValues": component_values,
    }

    if actioners:
        payload["targetSelectActioners"] = actioners

    try:
        data = await dingtalk_request(
            "POST",
            CREATE_INSTANCE_PATH,
            json=payload,
        )
    except Exception as exc:  # noqa: BLE001
        return {
            "success": False,
            "submitted": False,
            "stage": "api",
            "formName": form_name,
            "processCode": process_code,
            "valueHints": value_hints,
            "formComponentValues": component_values,
            "skippedControls": skipped_controls,
            "reason": str(exc),
            "message": "钉钉接口提交失败",
        }

    instance_id = data.get("instanceId")

    if not instance_id:
        return {
            "success": False,
            "submitted": False,
            "stage": "api",
            "formName": form_name,
            "processCode": process_code,
            "valueHints": value_hints,
            "formComponentValues": component_values,
            "skippedControls": skipped_controls,
            "reason": f"钉钉未返回 instanceId：{data}",
            "message": "提交结果异常",
        }

    return {
        "success": True,
        "submitted": True,
        "instanceId": instance_id,
        "formName": form_name,
        "processCode": process_code,
        "valueHints": value_hints,
        "formComponentValues": component_values,
        "skippedControls": skipped_controls,
        "message": "表单提交成功",
    }


if __name__ == "__main__":
    mcp.run(transport="stdio")
