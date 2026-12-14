#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""钉钉外出审批 MCP Server（DDBizSuite · attendance.goout）。

对外工具：
    dingtalk_take_a_go_out
        查询外出模板 / 表单结构 / 时长，组装扁平外出套件并提交审批实例。

关键点：
    - 外出套件 extract=true，提交时是子控件扁平条目，
      不构造 DDBizSuite 容器。
    - 工具只负责提交外出表单，不自动设置自选审批人。
    - 如果模板含自选审批人节点，创建后请到钉钉客户端手动选择。
    - 时长 extValue 支持 generated / minimal / none / custom；
      公开时长接口不返回 compressedValue，generated 按服务端返回结构生成。

启动 MCP：
    python dingtalk_go_out_mcp.py
"""

from __future__ import annotations

import gzip
import json
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

try:
    import requests
except ImportError:
    print("缺少 requests 依赖，请先执行：python -m pip install requests")
    raise SystemExit(7)

try:
    from mcp.server.fastmcp import FastMCP
except ImportError:
    print("缺少 mcp 依赖，请先执行：python -m pip install mcp")
    raise SystemExit(7)


API_BASE = "https://api.dingtalk.com"
OAPI_BASE = "https://oapi.dingtalk.com"

TOKEN_PATH = "/v1.0/oauth2/accessToken"
TEMPLATE_LIST_PATH = "/v1.0/workflow/processes/userVisibilities/templates"
FORM_SCHEMA_PATH = "/v1.0/workflow/forms/schemas/processCodes"
FORECAST_PATH = "/v1.0/workflow/processes/forecast"
CREATE_PATH = "/v1.0/workflow/processInstances"
DURATION_CALC_PATH = "/v1.0/attendance/approvals/durations/calculate"

DEFAULT_PROCESS_CODE = "PROC-3E37F786-0594-44D6-84D0-890A85EF494C"
DEFAULT_USER_ID = "025861424151672834"
DEFAULT_DEPT_ID = 1
DEFAULT_COMPANY = "安徽四周围环保科技有限公司"
DEFAULT_REASON = "MCP外出连通性测试，请忽略"
DEFAULT_TEMPLATE_KEYWORD = "外出"

# 从手动创建的实例反推的排班段：08:30–17:30，9 小时在班，8 小时工时。
CHINA_TZ = timezone(timedelta(hours=8))
DEFAULT_SHIFT_START = "08:30"
DEFAULT_SHIFT_END = "17:30"
DEFAULT_SHIFT_DURATION_MINS = 540
DEFAULT_WORK_TIME_MINUTES = 480

FILE_DIR = Path(__file__).resolve().parent
REPO_ROOT = FILE_DIR.parent.parent

REASON_LABEL_HINTS = ("事由", "理由", "原因")
COMPANY_LABEL_HINTS = ("所属公司", "公司")

mcp = FastMCP("dingtalk-go-out")

_CLIENT: "DingTalkClient | None" = None

# 扫描部门/成员时的单请求超时，避免个别慢请求拖住整个扫描
SCAN_TIMEOUT = 12
SCAN_WORKERS = 5


# ============================================================
# 通用工具
# ============================================================

def mask(value: str, keep: int = 6) -> str:
    text = str(value or "")

    if not text:
        return "(空)"

    if len(text) <= keep:
        return text[:2] + "***"

    return text[:keep] + "***" + text[-2:]


def describe_error(payload: Any, text: str = "") -> dict:
    result: dict[str, Any] = {}

    if isinstance(payload, dict):
        for key in (
            "code",
            "message",
            "requestid",
            "requiredScopes",
            "errcode",
            "errmsg",
            "sub_code",
            "sub_msg",
        ):
            value = payload.get(key)

            if value not in (None, "", []):
                result[key] = value

    if not result and text:
        result["message"] = text[:1000]

    return result


def required_scopes(payload: Any) -> list[str]:
    if not isinstance(payload, dict):
        return []

    scopes = payload.get("requiredScopes")

    if isinstance(scopes, list):
        return [str(item) for item in scopes]

    detail = payload.get("accessdenieddetail")

    if isinstance(detail, dict):
        scopes = detail.get("requiredScopes")

        if isinstance(scopes, list):
            return [str(item) for item in scopes]

    return []


def label_array(props: dict) -> list[str]:
    label = props.get("label")

    if isinstance(label, str):
        text = label.strip()

        if text.startswith("["):
            try:
                parsed = json.loads(text)
            except json.JSONDecodeError:
                parsed = None

            if isinstance(parsed, list):
                return [str(item) for item in parsed if item not in (None, "")]

        return [text] if text else []

    if isinstance(label, list):
        result: list[str] = []

        for item in label:
            if item not in (None, ""):
                result.append(str(item))

        return result

    if label not in (None, ""):
        return [str(label)]

    return []


def label_text(props: dict) -> str:
    return " ".join(label_array(props))


def parse_option_objects(props: dict) -> list[dict]:
    raw_options = props.get("options") or []

    if not isinstance(raw_options, list):
        return []

    options: list[dict] = []

    for option in raw_options:
        if isinstance(option, dict):
            options.append(option)
            continue

        if isinstance(option, str):
            text = option.strip()

            if text.startswith("{"):
                try:
                    parsed = json.loads(text)
                except json.JSONDecodeError:
                    parsed = None

                if isinstance(parsed, dict):
                    options.append(parsed)
                    continue

            options.append({"raw": option})
            continue

        options.append({"raw": str(option)})

    return options


def option_value(option: dict) -> str:
    for key in ("value", "key", "name", "label", "text"):
        value = option.get(key)

        if value not in (None, ""):
            return str(value)

    return ""


def option_key(option: dict) -> str:
    for key in ("key", "value", "name", "label"):
        value = option.get(key)

        if value not in (None, ""):
            return str(value)

    return ""


def option_unit(option: dict) -> str:
    extension = option.get("extension")

    if isinstance(extension, dict):
        unit = extension.get("unit")

        if unit:
            return str(unit)

    for key in ("unit", "leaveViewUnit", "displayUnit"):
        value = option.get(key)

        if value not in (None, ""):
            return str(value)

    return ""


def normalize_unit(unit: str) -> str:
    text = str(unit or "").strip()

    mapping = {
        "hour": "hour",
        "hours": "hour",
        "halfhour": "halfHour",
        "half_hour": "halfHour",
        "limithour": "limitHour",
        "limit_hour": "limitHour",
        "day": "day",
        "days": "day",
        "halfday": "halfDay",
        "half_day": "halfDay",
        "按小时请假": "hour",
        "小时": "hour",
        "按天请假": "day",
        "天": "day",
        "按半天请假": "halfDay",
        "半天": "halfDay",
    }

    return mapping.get(text, mapping.get(text.lower(), text or "hour"))


def duration_unit_for_api(unit: str) -> str:
    normalized = normalize_unit(unit)

    if normalized in ("hour", "halfHour", "limitHour"):
        return "hour"

    if normalized == "day":
        return "day"

    if normalized == "halfDay":
        return "halfDay"

    return "hour"


def walk_controls(items: Any):
    for item in items or []:
        if not isinstance(item, dict):
            continue

        yield item
        yield from walk_controls(item.get("children") or [])


def extract_corp_id(url: str) -> str:
    if not url:
        return ""

    try:
        query = parse_qs(urlparse(url).query)
    except Exception:
        return ""

    for key in ("corpid", "corpId", "corp_id"):
        values = query.get(key)

        if values:
            return str(values[0]).strip()

    return ""


def next_test_date(days_ahead: int = 7):
    from datetime import date, timedelta

    target = date.today() + timedelta(days=days_ahead)

    while target.weekday() >= 5:
        target += timedelta(days=1)

    return target


def default_times(unit: str) -> tuple[str, str]:
    target = next_test_date()
    normalized = normalize_unit(unit)

    if normalized == "day":
        return target.isoformat(), target.isoformat()

    if normalized == "halfDay":
        return f"{target.isoformat()} 上午", f"{target.isoformat()} 上午"

    return f"{target.isoformat()} 09:00", f"{target.isoformat()} 18:00"


def normalize_time_pair(
    start: str,
    end: str,
    unit: str,
) -> tuple[str, str, str, str]:
    """返回 (suite_start, suite_end, api_start, api_end)。"""
    normalized = normalize_unit(unit)
    start = str(start or "").strip()
    end = str(end or "").strip()

    if normalized == "day":
        pattern = r"(\d{4}-\d{2}-\d{2})"
        ms = re.match(pattern, start)
        me = re.match(pattern, end)

        if not ms or not me:
            raise ValueError("按天外出的时间格式应为 yyyy-MM-dd")

        return ms.group(1), me.group(1), ms.group(1), me.group(1)

    if normalized == "halfDay":
        def split_half(value: str, default_period: str) -> tuple[str, str]:
            if "上午" in value:
                return value, value.replace("上午", "AM")

            if "下午" in value:
                return value, value.replace("下午", "PM")

            match = re.search(r"\b(AM|PM)\b", value, re.IGNORECASE)

            if match:
                period = match.group(1).upper()
                suite_value = re.sub(
                    r"\b(AM|PM)\b",
                    "上午" if period == "AM" else "下午",
                    value,
                    flags=re.IGNORECASE,
                )
                return suite_value, value

            dm = re.match(r"(\d{4}-\d{2}-\d{2})", value)

            if not dm:
                raise ValueError(
                    "按半天外出的时间格式应为 yyyy-MM-dd 上午/下午"
                )

            date_text = dm.group(1)
            return (
                f"{date_text} {default_period}",
                f"{date_text} {'AM' if default_period == '上午' else 'PM'}",
            )

        ss, aps = split_half(start, "上午")
        se, ape = split_half(end, "上午")
        return ss, se, aps, ape

    hour_pattern = r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}"

    if not re.fullmatch(hour_pattern, start) or not re.fullmatch(
        hour_pattern,
        end,
    ):
        raise ValueError("按小时外出的时间格式应为 yyyy-MM-dd HH:mm")

    return start, end, start, end


# ============================================================
# 凭证 / HTTP
# ============================================================

def parse_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}

    if not path.exists():
        return values

    try:
        text = path.read_text(encoding="utf-8-sig", errors="ignore")
    except OSError:
        return values

    for line in text.splitlines():
        line = line.strip()

        if not line or line.startswith("#") or "=" not in line:
            continue

        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip("\"'")

        if key:
            values[key] = value

    return values


def resolve_credentials() -> tuple[str, str, str]:
    env_id = os.getenv("DINGTALK_CLIENT_ID", "").strip()
    env_secret = os.getenv("DINGTALK_CLIENT_SECRET", "").strip()

    if env_id and env_secret:
        return env_id, env_secret, "环境变量"

    env_files: list[Path] = []
    extra_file = os.getenv("DINGTALK_ENV_FILE", "").strip()

    if extra_file:
        env_files.append(Path(extra_file).expanduser())

    env_files.extend(
        [
            Path(r"D:\Agent\Datasets\User_Accounts\.env"),
            REPO_ROOT / "smallest_datasets" / "User_Accounts" / ".env",
            REPO_ROOT / "Agent_Harness" / "Agent" / ".env",
            FILE_DIR / ".env",
        ]
    )

    for path in env_files:
        values = parse_env_file(path)
        client_id = str(values.get("DINGTALK_CLIENT_ID") or "").strip()
        client_secret = str(values.get("DINGTALK_CLIENT_SECRET") or "").strip()

        if client_id and client_secret:
            return client_id, client_secret, f".env：{path}"

    raise RuntimeError(
        "未找到 DINGTALK_CLIENT_ID / DINGTALK_CLIENT_SECRET。"
        "请设置环境变量或 DINGTALK_ENV_FILE。"
    )


class DingTalkClient:
    def __init__(self, client_id: str, client_secret: str, timeout: int = 30):
        self.client_id = client_id
        self.client_secret = client_secret
        self.timeout = timeout
        self.access_token = ""
        self._expires_at = 0.0

    def ensure_token(self) -> None:
        if self.access_token and time.monotonic() < self._expires_at:
            return

        status, payload, text = self._request(
            "POST",
            API_BASE + TOKEN_PATH,
            json_body={
                "appKey": self.client_id,
                "appSecret": self.client_secret,
            },
        )

        if status != 200 or not isinstance(payload, dict):
            raise RuntimeError(
                "获取钉钉 accessToken 失败："
                f"{describe_error(payload, text)}"
            )

        token = payload.get("accessToken") or payload.get("access_token")

        if not token:
            raise RuntimeError("钉钉未返回 accessToken")

        self.access_token = str(token)
        expire_in = int(payload.get("expireIn") or 7200)
        self._expires_at = time.monotonic() + max(expire_in - 300, 60)

    def _request(
        self,
        method: str,
        url: str,
        *,
        headers: dict | None = None,
        params: dict | None = None,
        json_body: Any = None,
        data_body: Any = None,
        timeout: int | None = None,
    ) -> tuple[int | None, Any, str]:
        try:
            response = requests.request(
                method,
                url,
                headers=headers,
                params=params,
                json=json_body,
                data=data_body,
                timeout=timeout or self.timeout,
            )
        except requests.RequestException as exc:
            return None, None, str(exc)

        try:
            payload = response.json()
        except ValueError:
            payload = None

        return response.status_code, payload, response.text[:4000]

    def api(
        self,
        method: str,
        path: str,
        *,
        params: dict | None = None,
        json_body: Any = None,
        timeout: int | None = None,
    ) -> tuple[int | None, Any, str]:
        self.ensure_token()
        headers = {
            "x-acs-dingtalk-access-token": self.access_token,
            "Content-Type": "application/json",
        }

        return self._request(
            method,
            API_BASE + path,
            headers=headers,
            params=params,
            json_body=json_body,
            timeout=timeout,
        )

    def oapi(
        self,
        method: str,
        path: str,
        *,
        params: dict | None = None,
        json_body: Any = None,
        timeout: int | None = None,
    ) -> tuple[int | None, Any, str]:
        self.ensure_token()
        query = dict(params or {})
        query["access_token"] = self.access_token

        return self._request(
            method,
            OAPI_BASE + path,
            params=query,
            data_body=json_body,
            timeout=timeout,
        )


def get_client() -> DingTalkClient:
    global _CLIENT

    if _CLIENT is None:
        client_id, client_secret, _source = resolve_credentials()
        _CLIENT = DingTalkClient(client_id, client_secret)

    return _CLIENT


# ============================================================
# 模板 / schema
# ============================================================

def list_templates(
    client: DingTalkClient,
    user_id: str,
    keyword: str,
) -> list[dict]:
    items: list[dict] = []
    next_token = 0

    for _ in range(50):
        params: dict[str, Any] = {
            "maxResults": 100,
            "nextToken": next_token,
        }

        if user_id:
            params["userId"] = user_id

        status, payload, text = client.api(
            "GET",
            TEMPLATE_LIST_PATH,
            params=params,
        )

        if status != 200 or not isinstance(payload, dict):
            raise RuntimeError(
                "查询审批模板失败："
                f"{describe_error(payload, text)}"
            )

        result = payload.get("result")

        if not isinstance(result, dict):
            raise RuntimeError("审批模板 result 格式异常")

        for raw in result.get("processList") or []:
            if not isinstance(raw, dict):
                continue

            name = str(raw.get("name") or "")

            if keyword and keyword.casefold() not in name.casefold():
                continue

            items.append(
                {
                    "name": name,
                    "processCode": str(raw.get("processCode") or ""),
                    "url": str(raw.get("url") or ""),
                    "dirName": str(raw.get("dirName") or ""),
                }
            )

        token = result.get("nextToken")

        if token in (None, "", 0, "0"):
            break

        try:
            next_token = int(token)
        except (TypeError, ValueError):
            break

    return items


def get_schema(client: DingTalkClient, process_code: str) -> dict:
    status, payload, text = client.api(
        "GET",
        FORM_SCHEMA_PATH,
        params={"processCode": process_code},
    )

    if status != 200 or not isinstance(payload, dict):
        raise RuntimeError(
            "获取表单 schema 失败："
            f"{describe_error(payload, text)}"
        )

    return payload


def find_go_out_suite(items: list[dict]) -> dict | None:
    for control in walk_controls(items):
        if control.get("componentName") != "DDBizSuite":
            continue

        props = control.get("props")

        if not isinstance(props, dict):
            continue

        if str(props.get("bizType") or "") == "attendance.goout":
            return control

    return None


def extract_go_out_info(
    schema_payload: dict,
    fallback_process_code: str,
) -> dict | None:
    result = schema_payload.get("result")

    if not isinstance(result, dict):
        return None

    schema_content = result.get("schemaContent")

    if not isinstance(schema_content, dict):
        schema_content = {}

    items = schema_content.get("items") or []

    if not isinstance(items, list):
        items = []

    suite = find_go_out_suite(items)

    if suite is None:
        return None

    suite_props = suite.get("props")

    if not isinstance(suite_props, dict):
        suite_props = {}

    children = suite.get("children") or []

    if not isinstance(children, list):
        children = []

    child_by_alias: dict[str, dict] = {}

    for child in children:
        if not isinstance(child, dict):
            continue

        props = child.get("props")

        if not isinstance(props, dict):
            continue

        alias = str(props.get("bizAlias") or "").strip()

        if alias:
            child_by_alias[alias] = child

    type_control = child_by_alias.get("type")
    type_props = (
        type_control.get("props")
        if isinstance(type_control, dict)
        and isinstance(type_control.get("props"), dict)
        else {}
    )
    type_options = parse_option_objects(type_props)
    child_visible = suite_props.get("childFieldVisible")

    if not isinstance(child_visible, dict):
        child_visible = {}

    type_visible = (
        child_visible.get("type") is not False
        and bool(type_options)
    )

    suite_unit = normalize_unit(suite_props.get("unit") or "hour")
    effective_unit = suite_unit

    if type_visible:
        selected_unit = option_unit(type_options[0]) if type_options else ""

        if selected_unit:
            effective_unit = normalize_unit(selected_unit)

    company_control = None
    reason_control = None
    photo_control = None

    for control in items:
        if not isinstance(control, dict):
            continue

        props = control.get("props")

        if not isinstance(props, dict):
            continue

        component = str(control.get("componentName") or "")
        text = label_text(props)

        if company_control is None and component == "DDSelectField":
            if any(hint in text for hint in COMPANY_LABEL_HINTS):
                company_control = control

        if reason_control is None and component in (
            "TextField",
            "TextareaField",
        ):
            if any(hint in text for hint in REASON_LABEL_HINTS):
                reason_control = control

        if photo_control is None and component == "DDPhotoField":
            photo_control = control

    return {
        "processCode": str(result.get("formCode") or fallback_process_code),
        "formName": str(result.get("name") or ""),
        "items": items,
        "suite": suite,
        "suiteProps": suite_props,
        "suiteUnit": suite_unit,
        "effectiveUnit": effective_unit,
        "typeControl": type_control,
        "typeProps": type_props,
        "typeOptions": type_options,
        "typeVisible": type_visible,
        "startControl": child_by_alias.get("startTime"),
        "finishControl": child_by_alias.get("finishTime"),
        "durationControl": child_by_alias.get("duration"),
        "travelerControl": child_by_alias.get("traveler"),
        "companyControl": company_control,
        "reasonControl": reason_control,
        "photoControl": photo_control,
        "pushTag": (
            (suite_props.get("push") or {}).get("pushTag")
            if isinstance(suite_props.get("push"), dict)
            else ""
        ),
    }


def control_props(control: dict | None) -> dict:
    if not isinstance(control, dict):
        return {}

    props = control.get("props")
    return props if isinstance(props, dict) else {}


def company_options(info: dict) -> list[str]:
    control = info.get("companyControl")

    if not isinstance(control, dict):
        return []

    props = control_props(control)
    result: list[str] = []

    for option in parse_option_objects(props):
        value = option_value(option)
        raw = option.get("raw")

        if value:
            result.append(value)
        elif raw not in (None, ""):
            result.append(str(raw))

    return result


def build_other_values(
    info: dict,
    reason: str,
    extra_form_values: dict | None,
) -> tuple[list[dict], list[str]]:
    values: list[dict] = []
    warnings: list[str] = []
    control = info.get("reasonControl")

    if isinstance(control, dict) and str(reason or "").strip():
        props = control_props(control)
        name = label_text(props)
        component = str(control.get("componentName") or "")

        if name:
            reason_item: dict[str, Any] = {
                "componentType": component,
                "name": name,
                "value": str(reason),
            }

            if props.get("id"):
                reason_item["id"] = str(props.get("id"))

            values.append(reason_item)
    elif reason:
        warnings.append("schema 中没有找到外出事由控件。")

    for key, value in (extra_form_values or {}).items():
        values.append({"name": str(key), "value": str(value)})

    return values, warnings


# ============================================================
# 部门 / 成员
# ============================================================





def fetch_sub_departments(
    client: DingTalkClient,
    dept_id: int,
) -> list[dict]:
    status, payload, text = client.oapi(
        "POST",
        "/topapi/v2/department/listsub",
        json_body={"dept_id": int(dept_id)},
        timeout=SCAN_TIMEOUT,
    )

    if status != 200 or not isinstance(payload, dict):
        return []

    if payload.get("errcode") not in (None, 0, "0"):
        return []

    result = payload.get("result") or []
    return [item for item in result if isinstance(item, dict)]


def fetch_department_users(
    client: DingTalkClient,
    dept_id: int,
    page_size: int = 100,
) -> list[dict]:
    users: list[dict] = []
    cursor = 0

    for _ in range(50):
        status, payload, text = client.oapi(
            "POST",
            "/topapi/v2/user/list",
            json_body={
                "dept_id": int(dept_id),
                "cursor": int(cursor),
                "size": max(1, min(int(page_size or 100), 100)),
            },
            timeout=SCAN_TIMEOUT,
        )

        if status != 200 or not isinstance(payload, dict):
            break

        if payload.get("errcode") not in (None, 0, "0"):
            break

        result = payload.get("result")

        if not isinstance(result, dict):
            break

        for item in result.get("list") or []:
            if isinstance(item, dict):
                users.append(item)

        if not result.get("has_more"):
            break

        next_cursor = result.get("next_cursor")

        if next_cursor in (None, ""):
            break

        try:
            cursor = int(next_cursor)
        except (TypeError, ValueError):
            break

    return users


def scan_company_directory(
    client: DingTalkClient,
    root_dept_id: int,
    limit: int = 200,
) -> list[dict]:
    limit = max(1, int(limit or 200))
    root_dept_id = int(root_dept_id)

    client.ensure_token()

    visited: set[int] = set()
    departments = []
    current: list[tuple[int, str]] = [(root_dept_id, "根部门")]

    while current and len(visited) < 200:
        next_level: list[tuple[int, str]] = []
        queued: set[int] = set()

        def fetch_subs(item: tuple[int, str]):
            dept_id, _name = item
            return item, fetch_sub_departments(client, dept_id)

        with ThreadPoolExecutor(max_workers=SCAN_WORKERS) as pool:
            futures = [
                pool.submit(fetch_subs, item) for item in current
            ]

            for future in as_completed(futures):
                try:
                    (dept_id, dept_name), subs = future.result()
                except Exception:
                    continue

                if dept_id in visited:
                    continue

                visited.add(dept_id)
                departments.append((dept_id, dept_name))

                for sub in subs:
                    try:
                        sub_id = int(sub.get("dept_id"))
                    except (TypeError, ValueError):
                        continue

                    if sub_id in visited or sub_id in queued:
                        continue

                    queued.add(sub_id)
                    next_level.append(
                        (
                            sub_id,
                            str(sub.get("name") or f"部门{sub_id}"),
                        )
                    )

        current = next_level

    seen: set[str] = set()
    candidates: list[dict] = []

    def fetch_users(item: tuple[int, str]):
        dept_id, _name = item
        return item, fetch_department_users(client, dept_id)

    with ThreadPoolExecutor(max_workers=SCAN_WORKERS) as pool:
        futures = [
            pool.submit(fetch_users, item) for item in departments
        ]

        for future in as_completed(futures):
            try:
                (_dept_id, dept_name), users = future.result()
            except Exception:
                continue

            for user in users:
                user_id = str(user.get("userid") or "").strip()
                name = str(user.get("name") or "")

                if not user_id or user_id in seen:
                    continue

                if user.get("active") is False:
                    continue

                seen.add(user_id)
                candidates.append(
                    {
                        "userId": user_id,
                        "name": name,
                        "deptName": dept_name,
                        "admin": bool(user.get("admin")),
                        "leader": bool(user.get("leader")),
                    }
                )

    candidates.sort(
        key=lambda item: (item.get("deptName") or "", item.get("name") or "")
    )

    return candidates[:limit]


def fetch_contact_user(client: DingTalkClient, user_id: str) -> dict:
    status, payload, text = client.oapi(
        "POST",
        "/topapi/v2/user/get",
        json_body={"userid": user_id, "language": "zh_CN"},
    )

    if status != 200 or not isinstance(payload, dict):
        return {"userId": user_id, "name": ""}

    if payload.get("errcode") not in (None, 0, "0"):
        return {"userId": user_id, "name": ""}

    result = payload.get("result")

    if not isinstance(result, dict):
        return {"userId": user_id, "name": ""}

    return {
        "userId": str(result.get("userid") or user_id),
        "name": str(result.get("name") or ""),
    }




# ============================================================
# 时长 / forecast / create
# ============================================================

def calculate_duration(
    client: DingTalkClient,
    user_id: str,
    from_time: str,
    to_time: str,
    duration_unit: str,
) -> tuple[dict | None, dict]:
    status, payload, text = client.api(
        "POST",
        DURATION_CALC_PATH,
        params={"userId": user_id},
        json_body={
            "bizType": 2,
            "fromTime": from_time,
            "toTime": to_time,
            "durationUnit": duration_unit,
            "calculateModel": 1,
        },
    )

    if status != 200 or not isinstance(payload, dict):
        return None, {
            "httpStatus": status,
            **describe_error(payload, text),
            "requiredScopes": required_scopes(payload),
        }

    result = payload.get("result")

    if not isinstance(result, dict):
        return None, {"httpStatus": status, "message": "result 格式异常"}

    return result, {}


def forecast_workflow(
    client: DingTalkClient,
    process_code: str,
    dept_id: int,
    user_id: str,
    form_component_values: list[dict],
) -> tuple[dict | None, dict]:
    status, payload, text = client.api(
        "POST",
        FORECAST_PATH,
        json_body={
            "processCode": process_code,
            "deptId": int(dept_id),
            "userId": user_id,
            "formComponentValues": form_component_values,
        },
    )

    if status != 200 or not isinstance(payload, dict):
        return None, {
            "httpStatus": status,
            **describe_error(payload, text),
        }

    result = payload.get("result")

    if not isinstance(result, dict):
        return None, {"message": "forecast result 格式异常"}

    return result, {}




def required_target_select_nodes(forecast_result: dict) -> list[dict]:
    rules = (
        forecast_result.get("workflowActivityRules")
        or forecast_result.get("workflowActivityRuleVOs")
        or []
    )

    nodes: list[dict] = []

    for rule in rules:
        if not isinstance(rule, dict):
            continue

        is_target = bool(
            rule.get("isTargetSelect") or rule.get("targetSelect")
        )
        actor = rule.get("workflowActor")

        if not is_target or not isinstance(actor, dict):
            continue

        if not bool(actor.get("required")):
            continue

        actor_type = str(actor.get("actorType") or "")

        if actor_type and not actor_type.startswith("approver"):
            continue

        actor_key = str(actor.get("actorKey") or "").strip()

        if not actor_key:
            continue

        nodes.append(
            {
                "activityId": rule.get("activityId") or "",
                "activityName": rule.get("activityName") or "",
                "actorKey": actor_key,
                "actorType": actor.get("actorType") or "approver",
                "actorSelectionType": actor.get("actorSelectionType") or "",
                "actorSelectionRange": actor.get("actorSelectionRange") or {},
                "allowedMulti": bool(actor.get("allowedMulti", True)),
            }
        )

    return nodes


def create_instance(
    client: DingTalkClient,
    payload: dict,
) -> tuple[dict | None, dict]:
    status, response, text = client.api(
        "POST",
        CREATE_PATH,
        json_body=payload,
    )

    if status != 200 or not isinstance(response, dict):
        return None, {
            "httpStatus": status,
            **describe_error(response, text),
        }

    instance_id = response.get("instanceId") or response.get("processInstanceId") or ""

    if not instance_id:
        return None, {
            "httpStatus": status,
            "message": "响应没有 instanceId",
            "response": response,
        }

    return response, {}


def get_instance_detail(
    client: DingTalkClient,
    instance_id: str,
) -> tuple[dict | None, dict]:
    status, payload, text = client.api(
        "GET",
        CREATE_PATH,
        params={"processInstanceId": instance_id},
    )

    if status != 200 or not isinstance(payload, dict):
        return None, {
            "httpStatus": status,
            **describe_error(payload, text),
        }

    result = payload.get("result")

    if not isinstance(result, dict):
        return None, {"message": "实例详情 result 格式异常"}

    return result, {}


# ============================================================
# payload
# ============================================================

def _round2(value: float) -> float:
    return float(
        Decimal(str(value)).quantize(
            Decimal("0.01"),
            rounding=ROUND_HALF_UP,
        )
    )


def _epoch_ms(value: str) -> int:
    parsed = datetime.strptime(value, "%Y-%m-%d %H:%M").replace(
        tzinfo=CHINA_TZ
    )
    return int(parsed.timestamp() * 1000)


def _date_ms(value: str) -> int:
    parsed = datetime.strptime(value, "%Y-%m-%d").replace(
        tzinfo=CHINA_TZ
    )
    return int(parsed.timestamp() * 1000)


def build_generated_duration_ext_value(
    *,
    duration_in_hour: float,
    duration_in_day: float,
    unit: str,
    start_value: str,
    end_value: str,
    user_id: str,
    shift_start: str,
    shift_end: str,
    shift_duration_mins: int,
    work_time_minutes: int,
) -> str:
    """按手动实例的结构生成时长 extValue（含 gzip compressedValue）。

    当前只针对 hour 单位；排班段默认 08:30–17:30 / 9 小时在班 / 8 小时工时。
    """
    normalized = normalize_unit(unit)

    if normalized not in ("hour", "halfHour", "limitHour"):
        raise ValueError("generated 时长模式目前只支持 hour 单位")

    start_dt = datetime.strptime(start_value, "%Y-%m-%d %H:%M").replace(
        tzinfo=CHINA_TZ
    )
    work_date = start_dt.strftime("%Y-%m-%d")
    shift_start_value = f"{work_date} {shift_start}"
    shift_end_value = f"{work_date} {shift_end}"

    start_ms = _epoch_ms(start_value)
    end_ms = _epoch_ms(end_value)
    shift_start_ms = _epoch_ms(shift_start_value)
    shift_end_ms = _epoch_ms(shift_end_value)
    work_date_ms = _date_ms(work_date)

    duration_minutes = _round2(float(duration_in_hour) * 60.0)
    duration_seconds = int(round(duration_minutes * 60))
    duration_day = _round2(
        duration_minutes / max(1, int(work_time_minutes))
    )

    class_section = {
        "durationMins": int(shift_duration_mins),
        "endAcross": 0,
        "endTime": shift_end_ms,
        "startAcross": 0,
        "startTime": shift_start_ms,
    }

    compressed_payload = {
        "calculateMode": 1,
        "detailList": [
            {
                "durationInDay": duration_day,
                "durationInHour": duration_in_hour,
                "durationInMinutes": duration_minutes,
                "durationInSecond": duration_seconds,
                "features": {
                    "applyFromTime": start_ms,
                    "applyToTime": end_ms,
                    "classSections": [class_section],
                    "isRest": False,
                    "version": "1.0",
                },
                "halfDayShift": False,
                "hasClass": False,
                "planId": -1,
                "workDate": work_date_ms,
                "workTimeMinutes": int(work_time_minutes),
            }
        ],
        "durationInDay": duration_day,
        "durationInHour": duration_in_hour,
        "durationInMinutes": duration_minutes,
        "durationUnit": "HOUR",
        "pushTag": "",
    }

    compressed_json = json.dumps(
        compressed_payload,
        ensure_ascii=False,
        separators=(",", ":"),
    )
    compressed_hex = gzip.compress(
        compressed_json.encode("utf-8"),
        mtime=0,
    ).hex()

    ext_payload = {
        "compressedValue": compressed_hex,
        "extension": "{\"tag\":\"\"}",
        "unit": "HOUR",
        "_from": start_value,
        "_overTimeApplyUserId": user_id,
        "pushTag": "",
        "detailList": [
            {
                "classInfo": {
                    "restSections": [],
                    "hasClass": False,
                    "sections": [
                        {
                            "endAcross": 0,
                            "startTime": shift_start_ms,
                            "endTime": shift_end_ms,
                            "startAcross": 0,
                        }
                    ],
                },
                "workDate": work_date_ms,
                "isRest": False,
                "workTimeMinutes": int(work_time_minutes),
                "approveInfo": {
                    "fromAcross": 0,
                    "toAcross": 0,
                    "fromTime": start_ms,
                    "durationInDay": duration_day,
                    "durationInHour": duration_in_hour,
                    "toTime": end_ms,
                },
            }
        ],
        "durationInDay": duration_day,
        "_to": end_value,
        "isModifiable": True,
        "durationInHour": duration_in_hour,
    }

    return json.dumps(
        ext_payload,
        ensure_ascii=False,
        separators=(",", ":"),
    )


def build_duration_ext_value(
    *,
    duration_in_hour: float,
    duration_in_day: float,
    unit: str,
    start_value: str,
    end_value: str,
    compressed_value: str,
) -> str:
    payload = {
        "durationInHour": duration_in_hour,
        "durationInDay": duration_in_day,
        "isModifiable": False,
        "unit": str(unit or "").upper(),
        "pushTag": "",
        "extension": "{\"tag\":\"\"}",
        "detailList": [],
        "compressedValue": compressed_value or "",
        "_from": start_value,
        "_to": end_value,
    }

    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def build_go_out_form_values(
    *,
    info: dict,
    company: str,
    start_value: str,
    end_value: str,
    duration_value: float,
    duration_in_hour: float,
    duration_in_day: float,
    unit: str,
    compressed_value: str,
    duration_ext_mode: str,
    duration_ext_value: str,
    selected_type_option: dict | None,
    traveler_user_ids: list[str],
    client: DingTalkClient,
    user_id: str,
    shift_start: str,
    shift_end: str,
    shift_duration_mins: int,
    work_time_minutes: int,
    include_empty_controls: bool,
    duration_value_as_string: bool,
    other_values: list[dict],
) -> list[dict]:
    values: list[dict] = []

    company_control = info.get("companyControl")

    if isinstance(company_control, dict):
        props = control_props(company_control)
        company_item: dict[str, Any] = {
            "componentType": "DDSelectField",
            "name": label_text(props) or "所属公司",
            "value": company,
        }

        if props.get("id"):
            company_item["id"] = str(props.get("id"))

        for option in parse_option_objects(props):
            if option_value(option) == company:
                company_item["extValue"] = json.dumps(
                    {
                        "label": company,
                        "key": option_key(option),
                    },
                    ensure_ascii=False,
                    separators=(",", ":"),
                )
                break

        values.append(company_item)

    type_props = info.get("typeProps") or {}
    type_control = info.get("typeControl") or {}

    # 官方文档：type 不可见（childFieldVisible.type=false 或 options 为空）
    # 时不收集、不组装 type 条目。
    if (
        isinstance(type_control, dict)
        and type_control
        and info.get("typeVisible")
        and selected_type_option
    ):
        option_value_text = option_value(selected_type_option)
        ext = {
            "label": option_value_text,
            "key": option_key(selected_type_option),
            "extension": selected_type_option.get("extension") or {},
        }
        values.append(
            {
                "componentType": "DDSelectField",
                "id": str(type_props.get("id") or ""),
                "name": label_text(type_props) or "外出类型",
                "value": option_value_text,
                "extValue": json.dumps(
                    ext,
                    ensure_ascii=False,
                    separators=(",", ":"),
                ),
            }
        )
    elif include_empty_controls and isinstance(type_control, dict) and type_control:
        # 兼容模式：部分公开 API 场景要求隐藏控件也提交空 value。
        values.append(
            {
                "componentType": "DDSelectField",
                "id": str(type_props.get("id") or ""),
                "name": label_text(type_props) or "外出类型",
                "value": "",
            }
        )

    start_props = control_props(info.get("startControl"))
    finish_props = control_props(info.get("finishControl"))
    duration_props = control_props(info.get("durationControl"))

    values.append(
        {
            "componentType": "DDDateField",
            "id": str(start_props.get("id") or ""),
            "name": label_text(start_props) or "开始时间",
            "value": start_value,
        }
    )
    values.append(
        {
            "componentType": "DDDateField",
            "id": str(finish_props.get("id") or ""),
            "name": label_text(finish_props) or "结束时间",
            "value": end_value,
        }
    )

    duration_item: dict[str, Any] = {
        "componentType": "NumberField",
        "id": str(duration_props.get("id") or ""),
        "name": label_text(duration_props) or "时长",
        # 官方文档：duration 的 value 是数字（回读时服务端会归一化为字符串）
        "value": (
            str(float(duration_value))
            if duration_value_as_string
            else float(duration_value)
        ),
    }

    mode = str(duration_ext_mode or "minimal").strip().lower()

    if mode == "custom":
        if not duration_ext_value:
            raise ValueError(
                "duration_ext_mode=custom 时必须提供 duration_ext_value"
            )
        duration_item["extValue"] = duration_ext_value
    elif mode == "generated":
        duration_item["extValue"] = build_generated_duration_ext_value(
            duration_in_hour=duration_in_hour,
            duration_in_day=duration_in_day,
            unit=unit,
            start_value=start_value,
            end_value=end_value,
            user_id=user_id,
            shift_start=shift_start,
            shift_end=shift_end,
            shift_duration_mins=int(shift_duration_mins),
            work_time_minutes=int(work_time_minutes),
        )
    elif mode == "minimal":
        duration_item["extValue"] = build_duration_ext_value(
            duration_in_hour=duration_in_hour,
            duration_in_day=duration_in_day,
            unit=unit,
            start_value=start_value,
            end_value=end_value,
            compressed_value=compressed_value,
        )
    # mode == "none" 时不带 extValue

    values.append(duration_item)

    if traveler_user_ids:
        traveler_props = control_props(info.get("travelerControl"))

        if traveler_props:
            traveler_ext = []

            for user_id in traveler_user_ids:
                contact = fetch_contact_user(client, user_id)
                traveler_ext.append(
                    {
                        "emplId": user_id,
                        "name": contact.get("name") or "",
                        "avatar": "",
                        "itemId": user_id,
                    }
                )

            values.append(
                {
                    "componentType": "InnerContactField",
                    "id": str(traveler_props.get("id") or ""),
                    "name": label_text(traveler_props) or "同行人",
                    "value": json.dumps(
                        traveler_user_ids,
                        ensure_ascii=False,
                        separators=(",", ":"),
                    ),
                    "extValue": json.dumps(
                        traveler_ext,
                        ensure_ascii=False,
                        separators=(",", ":"),
                    ),
                }
            )

    values.extend(other_values or [])

    if include_empty_controls:
        photo_control = info.get("photoControl")

        if isinstance(photo_control, dict):
            photo_props = control_props(photo_control)
            values.append(
                {
                    "componentType": "DDPhotoField",
                    "id": str(photo_props.get("id") or ""),
                    "name": label_text(photo_props) or "图片",
                    "value": "",
                }
            )

    return values


# ============================================================
# 核心工具
# ============================================================

def submit_take_a_go_out(
    *,
    originator_user_id: str,
    dept_id: int = 1,
    process_code: str = "",
    template_keyword: str = DEFAULT_TEMPLATE_KEYWORD,
    company: str = "",
    go_out_type: str = "",
    start_time: str = "",
    end_time: str = "",
    reason: str = "",
    traveler_user_ids: list[str] | None = None,
    approver_user_ids: list[str] | None = None,
    actioner_field: str = "actionerUserIds",
    corp_id: str = "",
    duration_hour: float = 0.0,
    duration_day: float = 0.0,
    compressed_value: str = "",
    duration_ext_mode: str = "minimal",
    duration_ext_value: str = "",
    shift_start: str = DEFAULT_SHIFT_START,
    shift_end: str = DEFAULT_SHIFT_END,
    shift_duration_mins: int = DEFAULT_SHIFT_DURATION_MINS,
    work_time_minutes: int = DEFAULT_WORK_TIME_MINUTES,
    skip_target_select: bool = False,
    include_empty_controls: bool = True,
    duration_value_as_string: bool = True,
    extra_form_values: dict | None = None,
    confirmed: bool = False,
) -> dict:
    originator_user_id = str(originator_user_id or "").strip()

    if not originator_user_id:
        return {
            "success": False,
            "stage": "failed",
            "message": "originator_user_id 不能为空",
        }

    actioner_field = str(actioner_field or "actionerUserIds").strip()

    if actioner_field not in ("actionerUserIds", "actionerStaffIds"):
        return {
            "success": False,
            "stage": "failed",
            "message": "actioner_field 只能是 actionerUserIds 或 actionerStaffIds",
        }

    approver_user_ids = [
        str(item).strip()
        for item in (approver_user_ids or [])
        if str(item).strip()
    ]
    traveler_user_ids = [
        str(item).strip()
        for item in (traveler_user_ids or [])
        if str(item).strip()
    ]

    try:
        client = get_client()
    except Exception as exc:
        return {"success": False, "stage": "failed", "message": str(exc)}

    # 1. 模板
    template_url = ""

    try:
        if process_code:
            process_code = str(process_code).strip()
            schema_payload = get_schema(client, process_code)
            info = extract_go_out_info(schema_payload, process_code)

            if info is None:
                return {
                    "success": False,
                    "stage": "unsupported",
                    "processCode": process_code,
                    "message": "模板中没有 attendance.goout 外出套件。",
                }
        else:
            templates = list_templates(
                client,
                originator_user_id,
                template_keyword,
            )
            candidates = []

            for template in templates[:30]:
                code = template.get("processCode") or ""

                if not code:
                    continue

                try:
                    schema_payload = get_schema(client, code)
                except Exception:
                    continue

                candidate_info = extract_go_out_info(schema_payload, code)

                if candidate_info is not None:
                    candidates.append(
                        {
                            "name": template.get("name") or "",
                            "processCode": code,
                            "url": template.get("url") or "",
                            "dirName": template.get("dirName") or "",
                        }
                    )

            if not candidates:
                return {
                    "success": False,
                    "stage": "need_template",
                    "message": "没有找到包含 attendance.goout 的外出模板。",
                    "templates": [],
                }

            if len(candidates) > 1:
                return {
                    "success": False,
                    "stage": "need_template",
                    "message": "找到多个外出模板，请指定 process_code。",
                    "templates": candidates,
                }

            process_code = candidates[0]["processCode"]
            template_url = candidates[0]["url"]
            schema_payload = get_schema(client, process_code)
            info = extract_go_out_info(schema_payload, process_code)

            if info is None:
                return {
                    "success": False,
                    "stage": "unsupported",
                    "processCode": process_code,
                    "message": "模板中没有 attendance.goout 外出套件。",
                }
    except Exception as exc:
        return {"success": False, "stage": "failed", "message": str(exc)}

    info["processCode"] = process_code

    if not template_url:
        try:
            for template in list_templates(
                client,
                originator_user_id,
                "",
            ):
                if template.get("processCode") == process_code:
                    template_url = template.get("url") or ""
                    break
        except Exception:
            template_url = ""

    if not corp_id:
        corp_id = extract_corp_id(template_url)

    corp_id = str(corp_id or "").strip()

    # 2. 所属公司
    company = str(company or "").strip()
    options = company_options(info)

    if options:
        if not company:
            return {
                "success": False,
                "stage": "need_company",
                "processCode": process_code,
                "message": "请指定 company（所属公司）。",
                "companies": options,
            }

        if company not in options:
            return {
                "success": False,
                "stage": "need_company",
                "processCode": process_code,
                "message": f"company={company!r} 不在可选范围内。",
                "companies": options,
            }

    # 3. 外出类型
    selected_type_option = None

    if info.get("typeVisible"):
        type_options = info.get("typeOptions") or []

        if not go_out_type:
            return {
                "success": False,
                "stage": "need_go_out_type",
                "processCode": process_code,
                "message": "请指定 go_out_type（外出类型）。",
                "goOutTypes": [
                    {
                        "value": option_value(option),
                        "key": option_key(option),
                        "unit": option_unit(option),
                    }
                    for option in type_options
                ],
            }

        selected_type_option = next(
            (
                option
                for option in type_options
                if option_value(option) == str(go_out_type).strip()
                or option_key(option) == str(go_out_type).strip()
            ),
            None,
        )

        if selected_type_option is None:
            return {
                "success": False,
                "stage": "need_go_out_type",
                "processCode": process_code,
                "message": f"go_out_type={go_out_type!r} 不在可选范围内。",
                "goOutTypes": [
                    {
                        "value": option_value(option),
                        "key": option_key(option),
                        "unit": option_unit(option),
                    }
                    for option in type_options
                ],
            }

    unit = info.get("effectiveUnit") or "hour"

    if selected_type_option is not None:
        selected_unit = option_unit(selected_type_option)

        if selected_unit:
            unit = normalize_unit(selected_unit)

    # 4. 时间
    if not start_time or not end_time:
        default_start, default_end = default_times(unit)
        return {
            "success": False,
            "stage": "need_time",
            "processCode": process_code,
            "message": "请指定 start_time / end_time。",
            "unit": unit,
            "suggested": {
                "start_time": default_start,
                "end_time": default_end,
            },
        }

    try:
        suite_start, suite_end, api_start, api_end = normalize_time_pair(
            start_time,
            end_time,
            unit,
        )
    except ValueError as exc:
        return {
            "success": False,
            "stage": "need_time",
            "processCode": process_code,
            "message": str(exc),
        }

    # 5. 时长
    duration_unit = duration_unit_for_api(unit)
    duration_result, duration_error = calculate_duration(
        client,
        originator_user_id,
        api_start,
        api_end,
        duration_unit,
    )

    duration_source = "api"

    if duration_result is None:
        fallback_hour = float(duration_hour or 0)
        fallback_day = float(duration_day or 0)

        if fallback_hour <= 0 and fallback_day <= 0:
            return {
                "success": False,
                "stage": "need_duration_permission",
                "processCode": process_code,
                "message": (
                    "服务端时长计算失败；请开通所需权限，"
                    "或传入 duration_hour / duration_day 做测试兜底。"
                ),
                "durationError": duration_error,
                "requiredScopes": duration_error.get("requiredScopes") or [],
            }

        duration_source = "fallback"

        if fallback_hour > 0:
            duration_in_hour = fallback_hour
            duration_in_day = fallback_hour / 8.0
        else:
            duration_in_day = fallback_day
            duration_in_hour = fallback_day * 8.0

        duration_value = (
            duration_in_hour
            if normalize_unit(unit) in ("hour", "halfHour", "limitHour")
            else duration_in_day
        )
        duration_detail = []
    else:
        try:
            duration_value = float(duration_result.get("duration"))
        except (TypeError, ValueError):
            return {
                "success": False,
                "stage": "failed",
                "message": "时长响应 duration 不是数字。",
            }

        duration_detail = duration_result.get("durationDetail") or []

        if normalize_unit(unit) in ("hour", "halfHour", "limitHour"):
            duration_in_hour = duration_value
            duration_in_day = duration_value / 8.0
        else:
            duration_in_day = duration_value
            duration_in_hour = duration_value * 8.0

    # 6. 其他非套件字段 + forecast
    other_values, warnings = build_other_values(
        info,
        reason,
        extra_form_values,
    )

    forecast_values: list[dict] = []

    company_control = info.get("companyControl")

    if isinstance(company_control, dict):
        props = control_props(company_control)
        forecast_values.append(
            {
                "name": label_text(props) or "所属公司",
                "value": company,
            }
        )

    forecast_values.extend(other_values)

    forecast_result, forecast_error = forecast_workflow(
        client,
        process_code,
        int(dept_id),
        originator_user_id,
        forecast_values,
    )

    target_nodes: list[dict] = []

    if forecast_result is not None:
        target_nodes = required_target_select_nodes(forecast_result)

    # 7. 审批人
    target_select_actioners: list[dict] | None = None

    if skip_target_select:
        target_select_actioners = None
        approver_user_ids = []
    elif target_nodes and not approver_user_ids:
        candidates: list[dict] = []
        seen_candidates: set[str] = set()

        for node in target_nodes:
            selection_range = node.get("actorSelectionRange") or {}

            for item in selection_range.get("approvals") or []:
                if not isinstance(item, dict):
                    continue

                user_id = str(
                    item.get("workNo")
                    or item.get("userId")
                    or ""
                ).strip()

                if not user_id or user_id in seen_candidates:
                    continue

                seen_candidates.add(user_id)
                candidates.append(
                    {
                        "userId": user_id,
                        "name": str(
                            item.get("userName")
                            or item.get("name")
                            or ""
                        ),
                        "deptName": "",
                    }
                )

        if not candidates:
            candidates = scan_company_directory(
                client,
                int(dept_id),
                limit=200,
            )

        return {
            "success": False,
            "stage": "need_approver",
            "processCode": process_code,
            "message": "该外出模板需要选择自选审批人，请提供 approver_user_ids。",
            "targetSelectNodes": target_nodes,
            "approverCandidates": candidates,
        }

    if (not skip_target_select) and target_nodes and approver_user_ids:
        for node in target_nodes:
            allowed_multi = bool(node.get("allowedMulti", True))
            user_ids = approver_user_ids

            if not allowed_multi and len(user_ids) > 1:
                user_ids = user_ids[:1]

            item = {
                "actionerKey": node["actorKey"],
                actioner_field: user_ids,
            }
            target_select_actioners = target_select_actioners or []
            target_select_actioners.append(item)

    # 8. 组装完整表单
    try:
        form_component_values = build_go_out_form_values(
            info=info,
            company=company,
            start_value=suite_start,
            end_value=suite_end,
            duration_value=duration_value,
            duration_in_hour=duration_in_hour,
            duration_in_day=duration_in_day,
            unit=unit,
            compressed_value=compressed_value,
            duration_ext_mode=duration_ext_mode,
            duration_ext_value=duration_ext_value,
            selected_type_option=selected_type_option,
            traveler_user_ids=traveler_user_ids,
            client=client,
            user_id=originator_user_id,
            shift_start=shift_start,
            shift_end=shift_end,
            shift_duration_mins=shift_duration_mins,
            work_time_minutes=work_time_minutes,
            include_empty_controls=include_empty_controls,
            duration_value_as_string=duration_value_as_string,
            other_values=other_values,
        )
    except Exception as exc:
        return {
            "success": False,
            "stage": "failed",
            "message": str(exc),
        }

    create_payload: dict[str, Any] = {
        "processCode": process_code,
        "originatorUserId": originator_user_id,
        "deptId": int(dept_id),
        "formComponentValues": form_component_values,
    }

    if target_select_actioners:
        create_payload["targetSelectActioners"] = target_select_actioners

    company_value = company

    summary = {
        "processCode": process_code,
        "formName": info["formName"],
        "company": company_value,
        "goOutType": (
            option_value(selected_type_option)
            if selected_type_option
            else ""
        ),
        "unit": unit,
        "time": {
            "suiteStart": suite_start,
            "suiteEnd": suite_end,
        },
        "duration": {
            "value": duration_value,
            "unit": unit,
            "durationInHour": duration_in_hour,
            "durationInDay": duration_in_day,
            "source": duration_source,
            "extMode": duration_ext_mode,
        },
        "targetSelectNodes": target_nodes,
        "targetSelectActioners": target_select_actioners,
        "skipTargetSelect": bool(skip_target_select),
        "formComponentValues": form_component_values,
        "forecast": forecast_result,
        "forecastError": forecast_error,
        "corpId": corp_id,
        "submitUrl": template_url,
        "warnings": warnings,
        "note": "创建后请在钉钉客户端确认审批人；如需调整可在客户端转交。",
    }

    if not confirmed:
        return {
            "success": True,
            "stage": "confirm",
            "message": "预检完成，请确认后把 confirmed 设置为 true 再调用。",
            **summary,
        }

    response, create_error = create_instance(client, create_payload)

    if response is None:
        return {
            "success": False,
            "stage": "failed",
            "message": "创建外出审批实例失败。",
            "createError": create_error,
            "payload": create_payload,
        }

    instance_id = response.get("instanceId") or response.get("processInstanceId") or ""
    detail = None
    detail_error: dict = {}

    for attempt in range(3):
        detail, detail_error = get_instance_detail(client, instance_id)

        if detail is not None and (
            detail.get("tasks") or detail.get("operationRecords")
        ):
            break

        if attempt < 2:
            time.sleep(0.8)

    result = {
        "success": True,
        "stage": "submitted",
        "message": "外出审批实例已创建。",
        "instanceId": instance_id,
        "response": response,
        "payload": create_payload,
        **summary,
    }

    if detail is not None:
        result["instanceDetail"] = {
            "status": detail.get("status"),
            "title": detail.get("title"),
            "originatorUserId": detail.get("originatorUserId"),
            "approverUserIds": detail.get("approverUserIds"),
            "tasks": detail.get("tasks") or [],
            "operationRecords": detail.get("operationRecords") or [],
        }
    else:
        result["instanceDetailError"] = detail_error

    return result




def scan_go_out_approvers(root_dept_id: int = 1, limit: int = 200) -> dict:
    try:
        client = get_client()
        candidates = scan_company_directory(
            client,
            int(root_dept_id),
            limit=int(limit),
        )
    except Exception as exc:
        return {"success": False, "message": str(exc)}

    return {
        "success": True,
        "count": len(candidates),
        "approvers": candidates,
    }


# ============================================================
# MCP 工具
# ============================================================

@mcp.tool()
def dingtalk_take_a_go_out(
    originator_user_id: str,
    dept_id: int = 1,
    process_code: str = "",
    template_keyword: str = DEFAULT_TEMPLATE_KEYWORD,
    company: str = "",
    go_out_type: str = "",
    start_time: str = "",
    end_time: str = "",
    reason: str = "",
    traveler_user_ids: list[str] | None = None,
    approver_user_ids: list[str] | None = None,
    actioner_field: str = "actionerUserIds",
    corp_id: str = "",
    duration_hour: float = 0.0,
    duration_day: float = 0.0,
    compressed_value: str = "",
    duration_ext_mode: str = "minimal",
    duration_ext_value: str = "",
    shift_start: str = DEFAULT_SHIFT_START,
    shift_end: str = DEFAULT_SHIFT_END,
    shift_duration_mins: int = DEFAULT_SHIFT_DURATION_MINS,
    work_time_minutes: int = DEFAULT_WORK_TIME_MINUTES,
    skip_target_select: bool = False,
    include_empty_controls: bool = True,
    duration_value_as_string: bool = True,
    extra_form_values: dict | None = None,
    confirmed: bool = False,
) -> dict:
    """提交钉钉外出审批（DDBizSuite · attendance.goout）。

    参数：
        originator_user_id: 发起人钉钉 userId。
        dept_id: 发起人部门 ID，默认 1。
        process_code: 外出模板 processCode；留空时按 template_keyword 自动查找。
        template_keyword: 自动查找模板时的名称关键词，默认“外出”。
        company: 所属公司，必须命中模板下拉选项。
        go_out_type: 外出类型；模板隐藏该字段时可留空。
        start_time / end_time: 起止时间，格式随有效单位：
            hour/halfHour/limitHour: yyyy-MM-dd HH:mm
            day: yyyy-MM-dd
            halfDay: yyyy-MM-dd 上午/下午
        reason: 外出事由。
        traveler_user_ids: 同行人 userId 列表，可选。
        approver_user_ids: 自选审批人 userId 列表；为空且 forecast 返回必选
            自选节点时，工具返回 need_approver 和候选人。
        actioner_field: 公开 API 用 actionerUserIds（默认）；
            dws 网关用 actionerStaffIds。
        corp_id: 企业 CorpId；留空时从模板 submitUrl 自动提取。
        duration_hour / duration_day: 服务端时长不可用时的测试兜底。
        compressed_value: 外出时长 extValue 的 compressedValue，可选。
        duration_ext_mode: minimal / none / custom / generated。
            minimal: 生成最小 extValue（compressedValue 可为空）
            none: 不传时长 extValue
            custom: 使用 duration_ext_value
            generated: 按手动实例结构生成完整 extValue（含 gzip compressedValue）
        duration_ext_value: custom 模式下的时长 extValue JSON 字符串。
        shift_start / shift_end: generated 模式的排班起止，默认 08:30 / 17:30。
        shift_duration_mins: generated 模式排班时长（分钟），默认 540。
        work_time_minutes: generated 模式每日工时（分钟），默认 480。
        skip_target_select: 为 true 时不提交 targetSelectActioners，
            先只创建表单，审批人后续在钉钉客户端手动选择。
        include_empty_controls: 兼容模式；隐藏控件/空图片也提交 value=""。
        duration_value_as_string: 兼容模式；duration 的 value 用字符串。
        extra_form_values: 额外表单字段，按控件 label 传值。
        confirmed: false 时只预检；true 时真正创建。

    返回 stage：
        need_template / need_company / need_go_out_type / need_time /
        need_duration_permission / need_approver / unsupported /
        confirm / submitted / failed
    """
    return submit_take_a_go_out(
        originator_user_id=originator_user_id,
        dept_id=dept_id,
        process_code=process_code,
        template_keyword=template_keyword,
        company=company,
        go_out_type=go_out_type,
        start_time=start_time,
        end_time=end_time,
        reason=reason,
        traveler_user_ids=traveler_user_ids,
        approver_user_ids=approver_user_ids,
        actioner_field=actioner_field,
        corp_id=corp_id,
        duration_hour=duration_hour,
        duration_day=duration_day,
        compressed_value=compressed_value,
        duration_ext_mode=duration_ext_mode,
        duration_ext_value=duration_ext_value,
        shift_start=shift_start,
        shift_end=shift_end,
        shift_duration_mins=shift_duration_mins,
        work_time_minutes=work_time_minutes,
        skip_target_select=skip_target_select,
        include_empty_controls=include_empty_controls,
        duration_value_as_string=duration_value_as_string,
        extra_form_values=extra_form_values,
        confirmed=confirmed,
    )




@mcp.tool()
def dingtalk_scan_go_out_approvers(
    root_dept_id: int = 1,
    limit: int = 200,
) -> dict:
    """扫描企业部门 / 成员，返回外出审批可选审批人。"""
    return scan_go_out_approvers(
        root_dept_id=root_dept_id,
        limit=limit,
    )


if __name__ == "__main__":
    mcp.run(transport="stdio")
