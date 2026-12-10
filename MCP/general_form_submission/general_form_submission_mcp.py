"""钉钉通用表单 MCP Server。

对外只暴露两个工具：
    1. dingtalk_find_approval_form_by_name
       按名称查询审批表单，返回模板信息和表单 schema，并标记该表单能否自动提交。

    2. dingtalk_submit_general_form
       把普通控件的 form_values 组装成钉钉 formComponentValues，预检后提交。

边界：
    - 普通自定义审批表单：可以自动提交。
    - 假勤/业务套件（DDBizSuite · attendance.*、DDHolidayField、
      InvoiceField、RecipientAccountField 等）：返回 stage="unsupported_suite"
      和 clientUrl，不调用钉钉创建接口。
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
from mcp.server.fastmcp import FastMCP


# ==================== 一、配置与常量 ====================

mcp = FastMCP("dingtalk-general-form")

DINGTALK_API_BASE = "https://api.dingtalk.com"
TEMPLATE_LIST_PATH = "/v1.0/workflow/processes/userVisibilities/templates"
FORM_SCHEMA_PATH = "/v1.0/workflow/forms/schemas/processCodes"
CREATE_INSTANCE_PATH = "/v1.0/workflow/processInstances"
FORECAST_PATH = "/v1.0/workflow/processes/forecast"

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

_access_token: str | None = None
_access_token_expires_at = 0.0
_token_lock = asyncio.Lock()


# ==================== 二、HTTP 与 accessToken ====================

def get_required_env(name: str) -> str:
    """读取必需的环境变量。"""
    value = os.getenv(name, "").strip()

    if not value:
        raise RuntimeError(f"缺少环境变量：{name}")

    return value


async def get_access_token() -> str:
    """获取并缓存钉钉企业内部应用 accessToken。"""
    global _access_token
    global _access_token_expires_at

    now = time.monotonic()

    if _access_token and now < _access_token_expires_at:
        return _access_token

    async with _token_lock:
        now = time.monotonic()

        if _access_token and now < _access_token_expires_at:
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
                f"HTTP {response.status_code}, "
                f"{response.text[:1000]}"
            )

        data = response.json()
        token = data.get("accessToken")

        if not token:
            raise RuntimeError(f"钉钉未返回 accessToken：{data}")

        expire_in = int(data.get("expireIn", 7200))

        _access_token = token
        _access_token_expires_at = (
            time.monotonic() + max(expire_in - 300, 60)
        )

        return token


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


# ==================== 三、数据归一化 ====================

def normalize_template(raw: Any) -> dict[str, Any]:
    """把钉钉模板列表中的单条记录归一化成固定字段。

    返回字段：
        name        表单名称
        url         钉钉客户端表单地址
        iconUrl     表单图标
        processCode 表单唯一码，提交时需要
        dirId       表单分组 ID
        dirName     表单分组名称
    """
    if not isinstance(raw, dict):
        return {"name": "", "processCode": ""}

    return {
        "name": raw.get("name") or "",
        "url": raw.get("url") or "",
        "iconUrl": raw.get("iconUrl") or "",
        "processCode": raw.get("processCode") or "",
        "dirId": raw.get("dirId") or "",
        "dirName": raw.get("dirName") or "",
    }


def normalize_schema_control(
    raw: Any,
    include_raw: bool = False,
) -> dict[str, Any]:
    """把钉钉 schema 中的单个控件归一化成固定结构。

    返回字段：
        componentName  控件类型（TextField / DDSelectField / DDBizSuite ...）
        id             控件 ID；套件子控件提交时会用到
        label          控件名称；form_values 的 key 必须与它一致
        bizAlias       业务别名（如补卡时间的 userCheckTime）
        bizType        套件业务类型（如 attendance.supply）
        required       是否必填
        placeholder    输入提示
        options        选项值列表
        optionItems    原始选项对象
        unit/format    单位、日期格式
        align/tableViewMode 明细展示属性
        text           文字说明内容
        children       子控件列表
        raw            可选，钉钉原始字段
    """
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


# ==================== 四、套件识别 ====================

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
    blocked = False

    for control in iter_controls(controls):
        component = control.get("componentName") or ""

        if component not in SUITE_COMPONENTS:
            continue

        label = str(control.get("label") or "").strip() or component
        biz_type = get_biz_type(control)

        # 假勤套件：补卡 / 请假 / 外出 / 加班等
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

        # 其他业务套件：必填，或内部存在必填子控件时，也不能盲目提交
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

    return {
        "blocked": blocked,
        "suiteTypes": sorted(set(suite_types)),
        "reasons": reasons,
    }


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
            "clientUrl": entry.get("url") or "",
        }
        return

    suite_info = analyze_suite_controls(schema.get("controls") or [])

    entry["submissionSupport"] = {
        "mode": "unsupported_suite" if suite_info["blocked"] else "general",
        "autoSubmit": not suite_info["blocked"],
        "suiteTypes": suite_info["suiteTypes"],
        "reasons": suite_info["reasons"],
        "clientUrl": entry.get("url") or "",
    }


# ==================== 五、查询：模板 / 表单 schema ====================

async def list_all_templates(
    user_id: str = "",
    max_results: int = 100,
    start_token: int = 0,
) -> list[dict[str, Any]]:
    """拉取企业全部（或指定用户可见）的审批模板，自动分页。

    返回：
        list[dict]，每项字段见 normalize_template()。
    """
    if not 1 <= max_results <= 100:
        raise ValueError("max_results 必须在 1 到 100 之间")

    items: list[dict[str, Any]] = []
    seen_process_codes: set[str] = set()
    page_count = 0
    current_token = start_token

    while True:
        page_count += 1
        if page_count > 1000:
            raise RuntimeError("分页次数超过 1000，已停止以避免无限循环")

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

        result = data.get("result")
        if not isinstance(result, dict):
            raise RuntimeError(f"钉钉返回结果格式异常：{data}")

        raw_items = result.get("processList") or []
        if not isinstance(raw_items, list):
            raise RuntimeError(f"钉钉返回的 processList 格式异常：{data}")

        for raw_item in raw_items:
            item = normalize_template(raw_item)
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

    return items


_template_url_cache: dict[str, str] = {}


async def find_template_url(process_code: str) -> str:
    """按 processCode 找到审批模板的客户端地址；失败时返回空字符串。"""
    process_code = process_code.strip()

    if not process_code:
        return ""

    if process_code in _template_url_cache:
        return _template_url_cache[process_code]

    try:
        templates = await list_all_templates(max_results=100)
    except Exception:  # noqa: BLE001
        return ""

    for item in templates:
        if str(item.get("processCode") or "") == process_code:
            url = str(item.get("url") or "")
            _template_url_cache[process_code] = url
            return url

    _template_url_cache[process_code] = ""
    return ""


async def get_form_schema(
    process_code: str,
    include_raw: bool = False,
) -> dict[str, Any]:
    """根据 processCode 拉取表单 schema。

    返回：
        success、processCode、name、memo、status、icon、creatorUserId、
        gmtCreate、gmtModified、formCode、formUuid、appUuid、
        schemaTitle、schemaIcon、controls、controlCount。
        controls 中每个控件的字段见 normalize_schema_control()。
    """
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


async def forecast_form(
    process_code: str,
    originator_user_id: str,
    dept_id: int,
    component_values: list[dict[str, Any]],
) -> dict[str, Any]:
    """调用流程预测接口，返回流程节点信息（只读，不会创建实例）。

    用于在真正创建审批前判断是否存在“必填的自选审批人/抄送人”节点。
    """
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
    """从流程预测结果中提取“必填的自选审批人/抄送人”节点。

    返回字段：
        activityId    节点 ID
        activityName  节点名称（如“审批人”“抄送人”）
        actorType     approver / notifier
        actorKey      创建实例时 targetSelectActioners 需要的 key
        required      固定为 True
    """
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
    """把 target_select_actioners 归一化成钉钉接口要求的形状。

    输入兼容：
        {"actionerKey": "...", "actionerUserIds": ["userId1", "userId2"]}
        {"actionerKey": "...", "actionerStaffIds": ["userId1", "userId2"]}
        {"actionerKey": "...", "actionerUserIds": "userId1,userId2"}

    输出：
        [{"actionerKey": "...", "actionerUserIds": ["userId1", "userId2"]}]
    """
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


# ==================== 七、对外工具 1：查找表单 ====================

@mcp.tool()
async def dingtalk_find_approval_form_by_name(
    form_name: str,
    exact_match: bool = False,
    user_id: str = "",
    max_results: int = 100,
    include_raw: bool = False,
) -> dict[str, Any]:
    """按名称查找企业审批表单，返回模板信息、表单 schema 和提交能力标记。

    ==================== 输入参数 ====================
    form_name: str
        要查找的表单名称，例如 "补卡申请"、"进出办公场所申请"。
    exact_match: bool = False
        True：只返回名称完全相等的表单。
        False：优先返回完全相等的；没有时再返回名称包含 form_name 的表单。
    user_id: str = ""
        限定查询某个员工可见的表单；留空表示查询企业全部表单。
    max_results: int = 100
        每页数量，范围 1-100；工具会自动翻页取完。
    include_raw: bool = False
        是否在 schema 的每个控件里附带钉钉原始字段 raw。

    ==================== 返回结构：未找到 ====================
    {
        "success": False,
        "found": False,
        "formName": "xxx",
        "exactMatch": False,
        "searchedCount": 76,
        "message": "企业内未找到名称为“xxx”的审批表单",
        "availableNames": ["表单1", "表单2", ...]
    }

    ==================== 返回结构：找到 ====================
    {
        "success": True,
        "found": True,
        "formName": "补卡申请",
        "exactMatch": False,
        "matchCount": 1,
        "forms": [
            {
                "name": "补卡申请",
                "url": "https://aflow.dingtalk.com/...",
                "iconUrl": "https://...",
                "processCode": "PROC-A8999896-...",
                "dirId": "...",
                "dirName": "假勤管理",
                "schema": { ...见下方 schema 结构... },
                "submissionSupport": {
                    "mode": "unsupported_suite",
                    "autoSubmit": False,
                    "suiteTypes": ["attendance.supply"],
                    "reasons": [
                        {
                            "control": "DDBizSuite",
                            "componentName": "DDBizSuite",
                            "bizType": "attendance.supply",
                            "reason": "该表单包含钉钉假勤套件控件..."
                        }
                    ],
                    "clientUrl": "https://aflow.dingtalk.com/..."
                }
            }
        ]
    }

    ==================== schema 结构 ====================
    {
        "success": True,
        "processCode": "PROC-...",
        "name": "补卡申请",
        "memo": "当员工考勤出现缺卡时...",
        "status": "PUBLISHED",
        "icon": "https://...",
        "creatorUserId": "bpms_system",
        "gmtCreate": "2020-12-04T11:49Z",
        "gmtModified": "2022-12-28T16:12Z",
        "formCode": "PROC-...",
        "formUuid": "FORM-...",
        "appUuid": "...",
        "schemaTitle": "补卡申请",
        "schemaIcon": "leave",
        "controlCount": 4,
        "controls": [
            {
                "componentName": "DDBizSuite",
                "id": "DDBizSuite-...",
                "label": "",
                "bizAlias": "supply",
                "bizType": "attendance.supply",
                "required": False,
                "placeholder": "",
                "options": [],
                "optionItems": [],
                "unit": "",
                "format": "",
                "align": "",
                "tableViewMode": "",
                "children": [
                    {
                        "componentName": "DDDateField",
                        "id": "DDDateField-...",
                        "label": "补卡时间",
                        "bizAlias": "userCheckTime",
                        "bizType": "",
                        "required": True,
                        "placeholder": "",
                        "options": [],
                        "optionItems": [],
                        "unit": "",
                        "format": "",
                        "align": "",
                        "tableViewMode": ""
                    }
                ]
            }
        ]
    }

    ==================== controls[] 字段说明 ====================
    componentName   控件类型，如 TextField、DDSelectField、DDDateRangeField、DDBizSuite。
    id              控件 ID；套件子控件提交时需要用到。
    label           控件名称；form_values 的 key 必须与它完全一致。
    bizAlias        业务别名，例如补卡时间的 userCheckTime。
    bizType         套件业务类型，例如 attendance.supply；普通控件为空。
    required        是否必填。
    options         单选/多选的选项值列表。
    optionItems     原始选项对象（含 value/key/extension）。
    unit/format     数字单位、日期格式，例如 yyyy-MM-dd。
    align/tableViewMode  明细/表格的展示属性。
    text            文字说明控件的内容。
    children        套件/明细控件的子控件列表。

    ==================== submissionSupport 说明 ====================
    mode = "general"            普通表单，可以用通用工具自动提交。
    mode = "unsupported_suite"  假勤/业务套件，autoSubmit=False，
                                clientUrl 是钉钉客户端提交地址。
    mode = "unknown"            schema 获取失败，无法判断。
    """
    target = form_name.strip()

    if not target:
        raise ValueError("form_name 不能为空")

    templates = await list_all_templates(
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
                item.get("name") for item in templates if item.get("name")
            ],
        }

    forms: list[dict[str, Any]] = []

    for candidate in candidates:
        process_code = str(candidate.get("processCode") or "").strip()
        entry: dict[str, Any] = dict(candidate)

        if not process_code:
            entry["schema"] = None
            entry["schemaError"] = "模板缺少 processCode，无法获取 schema"
            attach_submission_support(entry)
            forms.append(entry)
            continue

        try:
            entry["schema"] = await get_form_schema(
                process_code,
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


# ==================== 六、控件值序列化 / 自动填充 ====================

def java_pattern_to_strftime(pattern: str) -> str:
    """把钉钉的 Java 日期模式转成 Python strftime 模式。

    例如：yyyy-MM-dd HH:mm -> %Y-%m-%d %H:%M。
    """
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
    """把时间戳或日期字符串解析成带中国时区的 datetime。

    支持：
        - datetime
        - 秒/毫秒时间戳（int/float/数字字符串）
        - DATETIME_FORMATS 中的字符串格式
    """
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


def format_date_value(control: dict[str, Any], value: Any) -> str:
    """按控件的 format 生成日期字符串。

    没有 format 时按 unit 推断：
        unit=天/day -> yyyy-MM-dd
        其他        -> yyyy-MM-dd HH:mm
    """
    parsed = parse_to_datetime(value)

    pattern = str(control.get("format") or "").strip()
    if not pattern:
        unit = str(control.get("unit") or "").strip()
        pattern = "yyyy-MM-dd" if unit in ("天", "day") else "yyyy-MM-dd HH:mm"

    return parsed.strftime(java_pattern_to_strftime(pattern))


def autofill_value(control: dict[str, Any], now: datetime) -> Any:
    """按控件类型生成一个用于联调的测试值；无法自动填充时返回 None。

    支持：
        TextField/TextareaField -> "自动化测试内容"
        PhoneField              -> "13800138000"
        Number/Money/Star       -> "1"
        DDSelectField           -> 第一个选项
        DDMultiSelectField      -> [第一个选项]
        DDDateField             -> 当前时间
    """
    component = control.get("componentName") or ""
    options = [str(o) for o in control.get("options") or []]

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
    """按控件类型把 Python 值序列化成钉钉要求的字符串。

    常见格式：
        Text/Number/Money/Phone -> 普通字符串
        DDSelectField           -> 选项字符串
        DDMultiSelectField      -> JSON 数组字符串
        DDDateField             -> 日期字符串
        DDDateRangeField        -> JSON 数组字符串（两个日期）
        DDPhotoField/联系人/部门 -> JSON 数组字符串
        DDAttachment            -> JSON 数组字符串（文件对象）
        套件控件                 -> None（不直接提交）
    """
    component = control.get("componentName") or ""
    options = [str(o) for o in control.get("options") or []]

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
        items = value if isinstance(value, (list, tuple)) else [value, value]
        if len(items) != 2:
            raise ValueError("时间区间需要两个时间值")
        return json.dumps(
            [format_date_value(control, item) for item in items],
            ensure_ascii=False,
        )

    if component in (
        "DDPhotoField",
        "AddressField",
        "InnerContactField",
        "DepartmentField",
        "RelateField",
        "FormRelateField",
    ):
        items = value if isinstance(value, (list, tuple)) else [value]
        return json.dumps([str(item) for item in items], ensure_ascii=False)

    if component in SUITE_COMPONENTS:
        return None

    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)

    return str(value)


def analyze_controls(
    controls: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """把顶层控件拆成两类。

    返回：
        fields      普通字段，会参与 formComponentValues 组装
        unsupported 套件控件（DDBizSuite/DDHolidayField/...），单独处理
    """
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


def build_component_values(
    fields: list[dict[str, Any]],
    provided: dict[str, Any],
    auto_fill_missing: bool,
    now: datetime,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """根据控件定义和 form_values 组装 formComponentValues。

    返回：
        component_values 可直接放入钉钉请求的 [{"name": ..., "value": ...}]
        problems         必填缺失或值格式错误的原因列表
    """
    component_values: list[dict[str, Any]] = []
    problems: list[dict[str, Any]] = []

    for control in fields:
        component = control.get("componentName") or ""
        label = str(control.get("label") or "").strip()
        required = bool(control.get("required"))

        has_value = (
            label in provided
            and provided[label] not in (None, "", [], {})
        )
        value = provided[label] if has_value else None

        if value is None and auto_fill_missing:
            value = autofill_value(control, now)

        if value is None:
            if required:
                problems.append(
                    {
                        "control": label or component,
                        "componentName": component,
                        "reason": "缺少必填值，且该控件不支持自动填充，请在 form_values 中提供",
                    }
                )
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

        component_values.append({"name": label, "value": serialized})

    return component_values, problems


# ==================== 八、对外工具 2：提交表单 ====================

@mcp.tool()
async def dingtalk_submit_general_form(
    form_name: str,
    process_code: str,
    originator_user_id: str,
    dept_id: int,
    form_values: dict[str, Any] | None = None,
    schema: dict[str, Any] | None = None,
    auto_fill_missing: bool = True,
    confirmed: bool = False,
    target_select_actioners: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """通用表单自动提交。

    适用：
        - 普通自定义审批表单（TextField / TextareaField / DDSelectField /
          DDMultiSelectField / DDDateField / DDDateRangeField /
          InnerContactField / DepartmentField / DDPhotoField 等）。
        - 假勤/业务套件（DDBizSuite · attendance.*、DDHolidayField、
          InvoiceField、RecipientAccountField 等）会被拦截，返回
          stage="unsupported_suite" 和 clientUrl，不会调用钉钉创建接口。

    提交前会先调用流程预测接口；如果存在必填的自选审批人/抄送人，
    会返回 stage="need_approvers" 和 targetSelectNodes，补传
    target_select_actioners 后再次调用即可。

    ==================== 输入参数 ====================
    form_name: str
        表单名称，用于回显。
    process_code: str
        表单模板 processCode，例如 "PROC-A8999896-..."。
    originator_user_id: str
        发起人 userId，不是姓名或手机号。
    dept_id: int
        发起人部门 ID；根部门通常传 -1，具体以用户详情为准。
    form_values: dict[str, Any] | None = None
        控件值，格式 {控件label: 值}。key 必须与 schema.controls[].label 完全一致。
        常见写法：
            {
                "文本字段": "内容",
                "数字字段": "1",
                "单选框": "选项A",
                "多选框": ["选项A", "选项B"],
                "日期": "2026-12-10",
                "时间区间": ["2026-12-10 09:00", "2026-12-10 18:00"],
                "联系人": ["userId1", "userId2"],
                "部门": [123, 456],
                "图片": ["https://example.com/a.jpg"],
                "附件": [
                    {
                        "spaceId": "...",
                        "fileName": "...",
                        "fileSize": "...",
                        "fileType": "...",
                        "fileId": "..."
                    }
                ]
            }
        注意：DDDateRangeField 的 label 可能长这样：
            '["预计进入时间","预计离开时间"]'
        key 必须原样使用这个字符串。
    schema: dict[str, Any] | None = None
        「按名称查找表单」返回的 schema；留空时工具会内部重新拉取。
    auto_fill_missing: bool = True
        True：缺失值按控件类型自动填充测试值（文本、数字、日期、单选第一项等）。
        False：缺失的必填值不自动填，直接进入预检失败。
    confirmed: bool = False
        False：只做预检，不调用钉钉创建接口。
        True：预检通过后真实创建审批实例。
    target_select_actioners: list[dict[str, Any]] | None = None
        必填的自选审批人/抄送人选择结果。只有流程预测返回
        stage="need_approvers" 时才需要传。格式：
            [
                {
                    "actionerKey": "manual_sid-...",
                    "actionerUserIds": ["userId1", "userId2"]
                }
            ]
        也兼容 actionerStaffIds 或逗号分隔字符串。

    ==================== 返回结构：成功 ====================
    {
        "success": True,
        "submitted": True,
        "instanceId": "...",
        "formName": "...",
        "processCode": "PROC-...",
        "formComponentValues": [
            {"name": "当前体温", "value": "36"},
            {
                "name": "[\\"预计进入时间\\",\\"预计离开时间\\"]",
                "value": "[\\"2026-12-10 09:00\\",\\"2026-12-10 18:00\\"]"
            }
        ],
        "skippedControls": [],
        "message": "表单提交成功"
    }

    ==================== 返回结构：待确认 ====================
    {
        "success": False,
        "submitted": False,
        "stage": "confirm",
        "formName": "...",
        "processCode": "PROC-...",
        "formComponentValues": [...],
        "skippedControls": [...],
        "message": "预检通过，可提交；请确认后把 confirmed 设置为 true 再调用"
    }

    ==================== 返回结构：预检失败 ====================
    {
        "success": False,
        "submitted": False,
        "stage": "precheck",
        "formName": "...",
        "processCode": "PROC-...",
        "reasons": [
            {
                "control": "控件名称",
                "componentName": "DDDateRangeField",
                "bizType": "",
                "reason": "缺少必填值，且该控件不支持自动填充，请在 form_values 中提供"
            }
        ],
        "formComponentValues": [...],
        "skippedControls": [...],
        "message": "表单校验未通过，未提交到钉钉"
    }

    说明：如果最终没有任何可提交字段（例如整张表单都是选填，且
    auto_fill_missing=False），也会返回 stage="precheck"，不会调用钉钉。

    ==================== 返回结构：假勤/业务套件 ====================
    {
        "success": False,
        "submitted": False,
        "stage": "unsupported_suite",
        "formName": "补卡申请",
        "processCode": "PROC-...",
        "suiteTypes": ["attendance.supply"],
        "reasons": [...],
        "formComponentValues": [...],
        "clientUrl": "https://aflow.dingtalk.com/...",
        "message": "该表单包含钉钉业务/假勤套件控件，通用接口不能自动提交；请在钉钉客户端提交"
    }

    ==================== 返回结构：钉钉接口失败 ====================
    {
        "success": False,
        "submitted": False,
        "stage": "api",
        "formName": "...",
        "processCode": "PROC-...",
        "formComponentValues": [...],
        "skippedControls": [...],
        "reason": "钉钉接口调用失败：...",
        "message": "钉钉接口提交失败"
    }

    ==================== 返回结构：需要选择审批人/抄送人 ====================
    {
        "success": False,
        "submitted": False,
        "stage": "need_approvers",
        "formName": "...",
        "processCode": "PROC-...",
        "formComponentValues": [...],
        "skippedControls": [...],
        "targetSelectNodes": [
            {
                "activityId": "...",
                "activityName": "审批人",
                "actorType": "approver",
                "actorKey": "manual_sid-...",
                "required": True
            }
        ],
        "allTargetSelectNodes": [...],
        "message": "该表单需要选择审批人/抄送人，请提供 target_select_actioners 后重试"
    }

    ==================== 返回结构：流程预测失败 ====================
    {
        "success": False,
        "submitted": False,
        "stage": "forecast_api",
        "formName": "...",
        "processCode": "PROC-...",
        "formComponentValues": [...],
        "skippedControls": [...],
        "reason": "流程预测接口调用失败：...",
        "message": "流程预测失败，未提交；请检查权限或稍后重试"
    }

    ==================== stage 说明 ====================
    "confirm"           预检通过，等待 confirmed=True。
    "precheck"          本地预检未通过，没有调用钉钉。
    "unsupported_suite" 假勤/业务套件，没有调用钉钉，clientUrl 可客户端提交。
    "need_approvers"    流程预测发现必选自选审批人/抄送人，需要提供
                        target_select_actioners 后再次调用。
    "forecast_api"      流程预测接口失败，未创建实例。
    "api"               已调用钉钉，但接口返回错误或没有 instanceId。
    """
    # 1. 校验并准备输入。
    process_code = process_code.strip()
    originator_user_id = originator_user_id.strip()

    if not process_code:
        raise ValueError("process_code 不能为空")

    if not originator_user_id:
        raise ValueError("originator_user_id 不能为空")

    provided = dict(form_values or {})
    actioners = normalize_target_select_actioners(target_select_actioners)

    # 2. 没有传 schema 时，内部重新拉取一份。
    if not schema or not schema.get("controls"):
        schema = await get_form_schema(process_code, include_raw=False)

    # 3. 拆分普通字段和套件控件。
    controls = schema.get("controls") or []
    fields, unsupported = analyze_controls(controls)

    # 4. 组装普通控件的 formComponentValues。
    now = datetime.now(CHINA_TZ)

    component_values, value_problems = build_component_values(
        fields=fields,
        provided=provided,
        auto_fill_missing=auto_fill_missing,
        now=now,
    )

    # 5. 假勤套件（DDBizSuite · attendance.* / DDHolidayField）
    #    以及“有必填子控件”的其他套件：通用接口无法可靠提交。
    #    这里必须在跳过选填套件之前判断，否则会漏掉 DDBizSuite 内部的必填子控件。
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
            "formComponentValues": component_values,
            "clientUrl": client_url,
            "message": (
                "该表单包含钉钉业务/假勤套件控件，"
                "通用接口不能自动提交；请在钉钉客户端提交"
            ),
        }

    # 6. 其他套件控件：选填的跳过，必填的进入预检失败。
    reasons: list[dict[str, Any]] = []
    skipped_controls: list[dict[str, Any]] = []

    for control in unsupported:
        component = control.get("componentName") or ""
        label = str(control.get("label") or "").strip() or component
        biz_type = get_biz_type(control)

        # 选填的套件控件：直接跳过，不阻止提交
        if not control.get("required"):
            skipped_controls.append(
                {
                    "control": label,
                    "componentName": component,
                    "bizType": biz_type,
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

    # 7. 本地预检：有必填缺失、值格式问题，或没有任何可提交字段时，不调用钉钉。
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
            "formComponentValues": component_values,
            "skippedControls": skipped_controls,
            "message": "表单校验未通过，未提交到钉钉",
        }

    # 8. 未确认时只返回预检结果，不创建实例。
    if not confirmed:
        return {
            "success": False,
            "submitted": False,
            "stage": "confirm",
            "formName": form_name,
            "processCode": process_code,
            "formComponentValues": component_values,
            "skippedControls": skipped_controls,
            "message": (
                "预检通过，可提交；请确认后把 confirmed 设置为 true 再调用"
            ),
        }

    # 9. 流程预测：检查是否存在必填的自选审批人/抄送人节点。
    #    漏选会创建成功但流程挂起，所以必须先预测并补齐。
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
            "formComponentValues": component_values,
            "skippedControls": skipped_controls,
            "reason": str(exc),
            "message": "流程预测失败，未提交；请检查权限或稍后重试",
        }

    target_nodes = extract_target_select_nodes(forecast_result)
    provided_keys = {item["actionerKey"] for item in actioners}
    missing_nodes = [
        node for node in target_nodes if node["actorKey"] not in provided_keys
    ]

    if missing_nodes:
        return {
            "success": False,
            "submitted": False,
            "stage": "need_approvers",
            "formName": form_name,
            "processCode": process_code,
            "formComponentValues": component_values,
            "skippedControls": skipped_controls,
            "targetSelectNodes": missing_nodes,
            "allTargetSelectNodes": target_nodes,
            "message": (
                "该表单需要选择审批人/抄送人，"
                "请提供 target_select_actioners 后重试"
            ),
        }

    # 只保留流程预测中真实存在的节点，避免多余 key 导致接口报错。
    valid_keys = {node["actorKey"] for node in target_nodes}
    actioners = [
        item for item in actioners if item["actionerKey"] in valid_keys
    ]

    # 10. 组装钉钉创建审批实例的请求体。
    payload = {
        "processCode": process_code,
        "originatorUserId": originator_user_id,
        "deptId": int(dept_id),
        "formComponentValues": component_values,
    }

    if actioners:
        payload["targetSelectActioners"] = actioners

    # 11. 调用钉钉创建接口。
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
            "formComponentValues": component_values,
            "skippedControls": skipped_controls,
            "reason": str(exc),
            "message": "钉钉接口提交失败",
        }

    # 12. 解析 instanceId；没有返回视为提交异常。
    instance_id = data.get("instanceId")

    if not instance_id:
        return {
            "success": False,
            "submitted": False,
            "stage": "api",
            "formName": form_name,
            "processCode": process_code,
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
        "formComponentValues": component_values,
        "skippedControls": skipped_controls,
        "message": "表单提交成功",
    }


# ==================== 九、MCP 启动 ====================

if __name__ == "__main__":
    # stdio 模式由 MCP Client 自动启动。
    # 不要在这里使用 print()，stdout 需要留给 MCP 协议。
    mcp.run(transport="stdio")
