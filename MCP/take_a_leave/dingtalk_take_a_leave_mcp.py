#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""钉钉请假审批 MCP Server（只负责提交表单）。

对外提供一个工具：
    dingtalk_take_a_leave
        查询请假模板 / 假期类型 / 时长，
        组装 DDHolidayField 表单并提交钉钉审批实例。

设计说明：
    - 本工具不自动扫描、不自动设置“发起人自选”审批人。
    - 审批单创建成功后，请在钉钉客户端手动选择审批人。
    - 这样不会再因为拿不到 actorKey 而创建出卡住的审批单。

运行方式：
    # 1. 直接运行测试（默认只读，只预检，不创建审批单）
    python dingtalk_take_a_leave_mcp.py

    # 2. 真实创建一张请假单（创建后手动去钉钉选审批人）
    python dingtalk_take_a_leave_mcp.py --execute --yes

    # 3. 作为 MCP Server 启动（供外部 Agent 调用）
    python dingtalk_take_a_leave_mcp.py --serve

凭证：
    优先读取环境变量：
        DINGTALK_CLIENT_ID
        DINGTALK_CLIENT_SECRET
        DINGTALK_CORP_ID（可选）
    也支持从以下 .env 读取：
        D:\\Agent\\Datasets\\User_Accounts\\.env
        smallest_datasets/User_Accounts/.env
        Agent_Harness/Agent/.env
        当前目录 .env
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from datetime import date, timedelta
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


# ============================================================
# 常量
# ============================================================

API_BASE = "https://api.dingtalk.com"
OAPI_BASE = "https://oapi.dingtalk.com"

TOKEN_PATH = "/v1.0/oauth2/accessToken"
TEMPLATE_LIST_PATH = "/v1.0/workflow/processes/userVisibilities/templates"
FORM_SCHEMA_PATH = "/v1.0/workflow/forms/schemas/processCodes"
FORECAST_PATH = "/v1.0/workflow/processes/forecast"
CREATE_PATH = "/v1.0/workflow/processInstances"

LEAVE_TYPE_LIST_PATH = "/topapi/attendance/vacation/type/list"
DURATION_CALC_PATH = "/v1.0/attendance/approvals/durations/calculate"

DEFAULT_PROCESS_CODE = "PROC-7E68A2A6-50E4-4959-BC56-CD0DDB311499"
DEFAULT_USER_ID = "025861424151672834"
DEFAULT_DEPT_ID = 1
DEFAULT_LEAVE_NAME = "事假"
DEFAULT_COMPANY = "安徽四周围智能装备制造有限公司"
DEFAULT_REASON = "MCP连通性测试，请忽略"
DEFAULT_TEMPLATE_KEYWORD = "请假"

FILE_DIR = Path(__file__).resolve().parent
REPO_ROOT = FILE_DIR.parent.parent

REASON_LABEL_HINTS = ("事由", "理由", "原因")
COMPANY_LABEL_HINTS = ("所属公司", "公司")

mcp = FastMCP("dingtalk-take-a-leave")

_CLIENT: "DingTalkClient | None" = None


# ============================================================
# 通用工具
# ============================================================

def configure_console_utf8() -> None:
    if sys.platform != "win32":
        return

    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)

        if reconfigure is None:
            continue

        try:
            reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def mask(value: str, keep: int = 6) -> str:
    text = str(value or "")

    if not text:
        return "(空)"

    if len(text) <= keep:
        return text[:2] + "***"

    return text[:keep] + "***" + text[-2:]


def safe_json(data: Any, limit: int = 12000) -> str:
    try:
        text = json.dumps(data, ensure_ascii=False, indent=2)
    except Exception:
        text = str(data)

    if len(text) > limit:
        text = text[:limit] + "\n...（已截断）"

    return text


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


def parse_json_list(text: Any) -> list | None:
    if not isinstance(text, str):
        return None

    value = text.strip()

    if not value.startswith("["):
        return None

    try:
        parsed = json.loads(value)
    except json.JSONDecodeError:
        return None

    return parsed if isinstance(parsed, list) else None


def label_array(props: dict) -> list[str]:
    label = props.get("label")

    if isinstance(label, str):
        parsed = parse_json_list(label)

        if parsed is not None:
            return [str(item) for item in parsed if item not in (None, "")]

        return [label] if label.strip() else []

    if isinstance(label, list):
        result: list[str] = []

        for item in label:
            parsed = parse_json_list(item)

            if parsed is not None:
                result.extend(
                    str(value)
                    for value in parsed
                    if value not in (None, "")
                )
                continue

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


def option_code(option: dict) -> str:
    for key in ("leaveCode", "leave_code", "value", "key"):
        value = option.get(key)

        if value not in (None, ""):
            return str(value)

    return ""


def option_name(option: dict) -> str:
    for key in ("name", "leaveName", "leave_name", "label", "text"):
        value = option.get(key)

        if value not in (None, ""):
            return str(value)

    return ""


def option_unit(option: dict) -> str:
    for key in ("unit", "leaveViewUnit", "leave_view_unit", "displayUnit"):
        value = option.get(key)

        if value not in (None, ""):
            return str(value)

    return ""


def type_code(item: dict) -> str:
    return str(item.get("leave_code") or item.get("leaveCode") or "")


def type_name(item: dict) -> str:
    return str(item.get("leave_name") or item.get("leaveName") or "")


def type_unit(item: dict) -> str:
    return str(
        item.get("leave_view_unit")
        or item.get("leaveViewUnit")
        or item.get("unit")
        or ""
    )


def normalize_template_unit(unit: str) -> str:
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
    normalized = normalize_template_unit(unit)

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


def next_test_date(days_ahead: int = 7) -> date:
    target = date.today() + timedelta(days=days_ahead)

    while target.weekday() >= 5:
        target += timedelta(days=1)

    return target


def default_times(unit: str) -> tuple[str, str]:
    target = next_test_date()
    normalized = normalize_template_unit(unit)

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
    normalized = normalize_template_unit(unit)
    start = str(start or "").strip()
    end = str(end or "").strip()

    if normalized == "day":
        date_pattern = r"(\d{4}-\d{2}-\d{2})"
        match_start = re.match(date_pattern, start)
        match_end = re.match(date_pattern, end)

        if not match_start or not match_end:
            raise ValueError("按天请假的时间格式应为 yyyy-MM-dd")

        suite_start = match_start.group(1)
        suite_end = match_end.group(1)
        return suite_start, suite_end, suite_start, suite_end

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

            date_match = re.match(r"(\d{4}-\d{2}-\d{2})", value)

            if not date_match:
                raise ValueError(
                    "按半天请假的时间格式应为 yyyy-MM-dd 上午/下午"
                )

            date_text = date_match.group(1)
            return (
                f"{date_text} {default_period}",
                f"{date_text} {'AM' if default_period == '上午' else 'PM'}",
            )

        suite_start, api_start = split_half(start, "上午")
        suite_end, api_end = split_half(end, "上午")
        return suite_start, suite_end, api_start, api_end

    hour_pattern = r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}"

    if not re.fullmatch(hour_pattern, start) or not re.fullmatch(
        hour_pattern,
        end,
    ):
        raise ValueError("按小时请假的时间格式应为 yyyy-MM-dd HH:mm")

    return start, end, start, end


# ============================================================
# 凭证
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


# ============================================================
# HTTP 客户端
# ============================================================

class DingTalkClient:
    def __init__(
        self,
        client_id: str,
        client_secret: str,
        timeout: int = 30,
    ):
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
    next_token: int = 0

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


def get_schema(
    client: DingTalkClient,
    process_code: str,
) -> dict:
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


def extract_holiday_info(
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

    controls = list(walk_controls(items))
    holiday = None

    for control in controls:
        if control.get("componentName") == "DDHolidayField":
            holiday = control
            break

    if holiday is None:
        return None

    props = holiday.get("props")

    if not isinstance(props, dict):
        props = {}

    push = props.get("push") if isinstance(props.get("push"), dict) else {}
    push_tag = str(push.get("pushTag") or "")
    attend_type_label = str(props.get("attendTypeLabel") or "")

    if not attend_type_label and push_tag:
        attend_type_label = push_tag + "类型"

    return {
        "processCode": str(result.get("formCode") or fallback_process_code),
        "formName": str(result.get("name") or ""),
        "controls": controls,
        "holiday": holiday,
        "props": props,
        "id": str(props.get("id") or ""),
        "labels": label_array(props),
        "labelText": label_text(props),
        "attendTypeLabel": attend_type_label,
        "pushTag": push_tag,
        "options": parse_option_objects(props),
        "required": bool(props.get("required")),
    }


def build_other_values(
    info: dict,
    reason: str,
    extra_form_values: dict | None,
) -> tuple[list[dict], list[str]]:
    values: list[dict] = []
    warnings: list[str] = []

    reason_control = None

    for control in info["controls"]:
        component = str(control.get("componentName") or "")
        props = control.get("props") if isinstance(control.get("props"), dict) else {}
        text = label_text(props)

        if component in ("TextField", "TextareaField") and any(
            hint in text for hint in REASON_LABEL_HINTS
        ):
            reason_control = control
            break

    if reason_control is not None and str(reason or "").strip():
        props = (
            reason_control.get("props")
            if isinstance(reason_control.get("props"), dict)
            else {}
        )
        name = label_text(props)

        if name:
            values.append({"name": name, "value": str(reason)})
    elif reason:
        warnings.append("schema 中没有找到请假事由控件。")

    for key, value in (extra_form_values or {}).items():
        values.append({"name": str(key), "value": str(value)})

    return values, warnings


def find_company_control(info: dict) -> dict | None:
    for control in info["controls"]:
        component = str(control.get("componentName") or "")

        if component != "DDSelectField":
            continue

        props = control.get("props") if isinstance(control.get("props"), dict) else {}
        text = label_text(props)

        if any(hint in text for hint in COMPANY_LABEL_HINTS):
            return control

    return None


def company_options(info: dict) -> list[str]:
    control = find_company_control(info)

    if control is None:
        return []

    props = control.get("props") if isinstance(control.get("props"), dict) else {}
    result: list[str] = []

    for option in parse_option_objects(props):
        name = option_name(option) or option_code(option)
        raw = option.get("raw")

        if name:
            result.append(name)
        elif raw not in (None, ""):
            result.append(str(raw))

    return result


# ============================================================
# 假期类型 / 时长
# ============================================================

def fetch_leave_types(
    client: DingTalkClient,
    op_user_id: str,
) -> list[dict]:
    status, payload, text = client.oapi(
        "POST",
        LEAVE_TYPE_LIST_PATH,
        json_body={
            "op_userid": op_user_id,
            "vacation_source": "all",
        },
    )

    if status != 200 or not isinstance(payload, dict):
        return []

    if payload.get("errcode") not in (None, 0, "0"):
        return []

    result = payload.get("result")

    if isinstance(result, list):
        return [item for item in result if isinstance(item, dict)]

    if isinstance(result, dict):
        for key in ("leave_types", "leaveTypes", "list", "items"):
            value = result.get(key)

            if isinstance(value, list):
                return [item for item in value if isinstance(item, dict)]

    return []


def type_hours_per_day(item: dict) -> float | None:
    raw = item.get("hours_in_per_day") or item.get("hoursInPerDay")

    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None

    if value <= 0:
        return None

    return value / 100.0


def certificate_threshold_hours(item: dict) -> float | None:
    certificate = item.get("leave_certificate") or item.get("leaveCertificate")

    if not isinstance(certificate, dict):
        return None

    if not bool(certificate.get("enable")):
        return None

    try:
        duration = float(certificate.get("duration"))
    except (TypeError, ValueError):
        return None

    unit = str(certificate.get("unit") or "").strip().lower()

    if unit == "day":
        return duration * 24.0

    if unit == "hour":
        return duration

    return None


def is_breastfeeding(item: dict) -> bool:
    biz_type = str(item.get("biz_type") or item.get("bizType") or "")
    name = (
        type_name(item)
        or str(item.get("name") or "")
        or str(item.get("leaveName") or "")
    )

    return biz_type == "breastfeeding_leave_new" or "哺乳" in name


def calculate_duration(
    client: DingTalkClient,
    user_id: str,
    from_time: str,
    to_time: str,
    duration_unit: str,
    leave_code: str,
) -> tuple[dict | None, dict]:
    status, payload, text = client.api(
        "POST",
        DURATION_CALC_PATH,
        params={"userId": user_id},
        json_body={
            "bizType": 3,
            "fromTime": from_time,
            "toTime": to_time,
            "durationUnit": duration_unit,
            "calculateModel": 1,
            "leaveCode": leave_code,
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
        return None, {
            "httpStatus": status,
            "message": "duration result 格式异常",
        }

    return result, {}


# ============================================================
# payload
# ============================================================

def build_form_component_values(
    *,
    info: dict,
    suite_t1: str,
    suite_t2: str,
    duration_value: float,
    unit: str,
    leave_name: str,
    leave_code: str,
    duration_in_hour: float,
    duration_in_day: float,
    duration_detail: Any,
    corp_id: str,
    other_values: list[dict],
) -> list[dict]:
    ext_value = {
        "durationInHour": duration_in_hour,
        "durationInDay": duration_in_day,
        "detailList": duration_detail if isinstance(duration_detail, list) else [],
        "corpId": corp_id,
        "unit": str(unit or "").upper(),
        "key": leave_code,
        "leaveParams": [
            corp_id,
            leave_code,
            suite_t1,
            suite_t2,
            None,
        ],
    }

    if info["pushTag"]:
        ext_value["pushTag"] = info["pushTag"]

    suite_item: dict[str, Any] = {
        "id": info["id"],
        "name": json.dumps(
            info["labels"],
            ensure_ascii=False,
            separators=(",", ":"),
        ),
        "value": json.dumps(
            [
                suite_t1,
                suite_t2,
                float(duration_value),
                unit,
                leave_name,
                info["attendTypeLabel"],
            ],
            ensure_ascii=False,
            separators=(",", ":"),
        ),
        "extValue": json.dumps(
            ext_value,
            ensure_ascii=False,
            separators=(",", ":"),
        ),
    }

    return [suite_item] + list(other_values or [])


def forecast_process(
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


def get_instance_detail(
    client: DingTalkClient,
    instance_id: str,
) -> tuple[dict | None, dict]:
    """只读回读审批实例详情（含 tasks / approverUserIds）。"""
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


def create_process_instance(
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

    instance_id = (
        response.get("instanceId")
        or response.get("processInstanceId")
        or ""
    )

    if not instance_id:
        return None, {
            "httpStatus": status,
            "message": "响应没有 instanceId",
            "response": response,
        }

    return response, {}


# ============================================================
# 核心工具
# ============================================================

def submit_take_a_leave(
    *,
    originator_user_id: str,
    dept_id: int = 1,
    process_code: str = "",
    template_keyword: str = DEFAULT_TEMPLATE_KEYWORD,
    leave_name: str = "",
    leave_code: str = "",
    start_time: str = "",
    end_time: str = "",
    company: str = "",
    reason: str = "",
    approver_user_ids: list[str] | None = None,
    actioner_field: str = "actionerUserIds",
    corp_id: str = "",
    duration_hour: float = 0.0,
    duration_day: float = 0.0,
    skip_target_select: bool = False,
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

    try:
        client = get_client()
    except Exception as exc:
        return {"success": False, "stage": "failed", "message": str(exc)}

    # --------------------------------------------------------
    # 1. 模板定位
    # --------------------------------------------------------
    template_url = ""

    try:
        if process_code:
            process_code = str(process_code).strip()
            schema_payload = get_schema(client, process_code)
            info = extract_holiday_info(schema_payload, process_code)

            if info is None:
                return {
                    "success": False,
                    "stage": "unsupported",
                    "processCode": process_code,
                    "message": "模板中没有 DDHolidayField，不是请假套件模板。",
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

                candidate_info = extract_holiday_info(schema_payload, code)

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
                    "message": "没有找到包含 DDHolidayField 的请假模板。",
                    "templates": [],
                }

            if len(candidates) > 1:
                return {
                    "success": False,
                    "stage": "need_template",
                    "message": "找到多个请假模板，请指定 process_code。",
                    "templates": candidates,
                }

            process_code = candidates[0]["processCode"]
            template_url = candidates[0]["url"]
            schema_payload = get_schema(client, process_code)
            info = extract_holiday_info(schema_payload, process_code)

            if info is None:
                return {
                    "success": False,
                    "stage": "unsupported",
                    "processCode": process_code,
                    "message": "模板中没有 DDHolidayField。",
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

    # --------------------------------------------------------
    # 2. 假期类型
    # --------------------------------------------------------
    option_candidates: list[dict] = []

    for option in info.get("options") or []:
        option_candidates.append(
            {
                "leaveCode": option_code(option),
                "leaveName": option_name(option),
                "unit": normalize_template_unit(option_unit(option)),
                "source": "schema",
                "raw": option,
            }
        )

    leave_types = fetch_leave_types(client, originator_user_id)

    if not option_candidates:
        for item in leave_types:
            option_candidates.append(
                {
                    "leaveCode": type_code(item),
                    "leaveName": type_name(item),
                    "unit": normalize_template_unit(type_unit(item)),
                    "source": "leave-types",
                    "raw": item,
                }
            )

    selected = None

    if leave_code:
        selected = next(
            (
                item
                for item in option_candidates
                if item["leaveCode"] == str(leave_code).strip()
            ),
            None,
        )
    elif leave_name:
        selected = next(
            (
                item
                for item in option_candidates
                if item["leaveName"] == str(leave_name).strip()
            ),
            None,
        )
    elif len(option_candidates) == 1:
        selected = option_candidates[0]

    if selected is None:
        return {
            "success": False,
            "stage": "need_leave_type",
            "processCode": process_code,
            "message": "请指定 leave_name 或 leave_code。",
            "leaveTypes": [
                {
                    "leaveName": item["leaveName"],
                    "leaveCode": item["leaveCode"],
                    "unit": item["unit"],
                }
                for item in option_candidates
            ],
        }

    if not selected["leaveCode"]:
        return {
            "success": False,
            "stage": "failed",
            "message": "选中的假期类型没有 leaveCode。",
        }

    selected_type = None

    for item in leave_types:
        if type_code(item) == selected["leaveCode"]:
            selected_type = item
            break

    if is_breastfeeding(selected_type or selected.get("raw") or {}):
        return {
            "success": False,
            "stage": "unsupported",
            "processCode": process_code,
            "message": "哺乳假不支持自动提交，请在钉钉客户端发起。",
            "submitUrl": template_url,
        }

    # --------------------------------------------------------
    # 3. 所属公司 / 其他控件
    # --------------------------------------------------------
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

    other_values, warnings = build_other_values(
        info,
        reason,
        extra_form_values,
    )

    if company:
        other_values.append({"name": "所属公司", "value": company})

    provided_names = {
        str(value.get("name") or "")
        for value in other_values
        if isinstance(value, dict)
    }

    missing_required = []
    required_options: dict[str, list[str]] = {}

    for control in info["controls"]:
        component = str(control.get("componentName") or "")
        props = control.get("props") if isinstance(control.get("props"), dict) else {}

        if component == "DDHolidayField":
            continue

        if not bool(props.get("required")):
            continue

        name = label_text(props)

        if name in provided_names:
            continue

        missing_required.append(name or component)

        if component in ("DDSelectField", "DDMultiSelectField"):
            values = []

            for option in parse_option_objects(props):
                text = option_name(option) or option_code(option)
                raw = option.get("raw")

                if text:
                    values.append(text)
                elif raw not in (None, ""):
                    values.append(str(raw))

            required_options[name or component] = values

    if missing_required:
        return {
            "success": False,
            "stage": "need_form_values",
            "processCode": process_code,
            "message": "缺少必填控件值。",
            "missingControls": missing_required,
            "options": required_options,
            "warnings": warnings,
        }

    # --------------------------------------------------------
    # 4. 时间 / 时长
    # --------------------------------------------------------
    unit = selected["unit"]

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
        suite_t1, suite_t2, api_t1, api_t2 = normalize_time_pair(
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

    duration_unit = duration_unit_for_api(unit)
    duration_result, duration_error = calculate_duration(
        client,
        originator_user_id,
        api_t1,
        api_t2,
        duration_unit,
        selected["leaveCode"],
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
            if normalize_template_unit(unit)
            in ("hour", "halfHour", "limitHour")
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
        hours_per_day = type_hours_per_day(selected_type or {})
        normalized = normalize_template_unit(unit)

        if normalized in ("hour", "halfHour", "limitHour"):
            duration_in_hour = duration_value
            duration_in_day = (
                duration_value / hours_per_day
                if hours_per_day
                else duration_value / 8.0
            )
        elif normalized == "day":
            duration_in_day = duration_value
            duration_in_hour = (
                duration_value * hours_per_day
                if hours_per_day
                else duration_value * 8.0
            )
        elif normalized == "halfDay":
            duration_in_day = duration_value
            duration_in_hour = (
                duration_value * hours_per_day
                if hours_per_day
                else duration_value * 8.0
            )
        else:
            duration_in_hour = duration_value
            duration_in_day = duration_value

    threshold_hours = certificate_threshold_hours(selected_type or {})

    if threshold_hours is not None and duration_in_hour >= threshold_hours:
        return {
            "success": False,
            "stage": "unsupported",
            "processCode": process_code,
            "message": (
                "本次请假达到证明材料阈值，无法自动提交；"
                "请让用户在钉钉客户端提交。"
            ),
            "submitUrl": template_url,
            "thresholdHours": threshold_hours,
            "durationInHour": duration_in_hour,
        }

    # --------------------------------------------------------
    # 5. 组装 + forecast + 创建（不设置审批人）
    # --------------------------------------------------------
    form_component_values = build_form_component_values(
        info=info,
        suite_t1=suite_t1,
        suite_t2=suite_t2,
        duration_value=duration_value,
        unit=unit,
        leave_name=selected["leaveName"],
        leave_code=selected["leaveCode"],
        duration_in_hour=duration_in_hour,
        duration_in_day=duration_in_day,
        duration_detail=duration_detail,
        corp_id=corp_id,
        other_values=other_values,
    )

    forecast_result, forecast_error = forecast_process(
        client,
        process_code,
        int(dept_id),
        originator_user_id,
        form_component_values,
    )

    target_nodes: list[dict] = []

    if forecast_result is not None:
        target_nodes = required_target_select_nodes(forecast_result)

    # 6. 自选审批人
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

        return {
            "success": False,
            "stage": "need_approver",
            "processCode": process_code,
            "message": "该请假模板需要选择自选审批人，请提供 approver_user_ids。",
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

    create_payload: dict[str, Any] = {
        "processCode": process_code,
        "originatorUserId": originator_user_id,
        "deptId": int(dept_id),
        "formComponentValues": form_component_values,
    }

    if target_select_actioners:
        create_payload["targetSelectActioners"] = target_select_actioners

    summary = {
        "processCode": process_code,
        "formName": info["formName"],
        "leaveType": {
            "leaveName": selected["leaveName"],
            "leaveCode": selected["leaveCode"],
            "unit": unit,
        },
        "company": company,
        "time": {
            "suiteStart": suite_t1,
            "suiteEnd": suite_t2,
        },
        "duration": {
            "value": duration_value,
            "unit": unit,
            "durationInHour": duration_in_hour,
            "durationInDay": duration_in_day,
            "source": duration_source,
        },
        "targetSelectNodes": target_nodes,
        "targetSelectActioners": target_select_actioners,
        "skipTargetSelect": bool(skip_target_select),
        "formComponentValues": form_component_values,
        "forecast": forecast_result,
        "forecastError": forecast_error,
        "corpId": corp_id,
        "submitUrl": template_url,
        "note": "创建后请在钉钉客户端确认审批人；如需调整可在客户端转交。",
    }

    if not confirmed:
        return {
            "success": True,
            "stage": "confirm",
            "message": "预检完成，请确认后把 confirmed 设置为 true 再调用。",
            **summary,
        }

    response, create_error = create_process_instance(
        client,
        create_payload,
    )

    if response is None:
        return {
            "success": False,
            "stage": "failed",
            "message": "创建审批实例失败。",
            "createError": create_error,
            "payload": create_payload,
        }

    instance_id = (
        response.get("instanceId")
        or response.get("processInstanceId")
        or ""
    )

    instance_detail = None
    detail_error: dict = {}

    # 审批任务有时会晚 1 秒左右才同步出来，短暂重试一次。
    for attempt in range(3):
        instance_detail, detail_error = get_instance_detail(
            client,
            instance_id,
        )

        if instance_detail is not None and (
            instance_detail.get("tasks")
            or instance_detail.get("operationRecords")
        ):
            break

        if attempt < 2:
            time.sleep(0.8)

    result = {
        "success": True,
        "stage": "submitted",
        "message": "请假审批实例已创建。",
        "instanceId": instance_id,
        "response": response,
        "payload": create_payload,
        **summary,
    }

    if instance_detail is not None:
        result["instanceDetail"] = {
            "status": instance_detail.get("status"),
            "title": instance_detail.get("title"),
            "originatorUserId": instance_detail.get("originatorUserId"),
            "approverUserIds": instance_detail.get("approverUserIds"),
            "tasks": instance_detail.get("tasks") or [],
            "operationRecords": instance_detail.get("operationRecords") or [],
        }
    else:
        result["instanceDetailError"] = detail_error

    return result


# ============================================================
# MCP 工具
# ============================================================

@mcp.tool()
def dingtalk_take_a_leave(
    originator_user_id: str,
    dept_id: int = 1,
    process_code: str = "",
    template_keyword: str = DEFAULT_TEMPLATE_KEYWORD,
    leave_name: str = "",
    leave_code: str = "",
    start_time: str = "",
    end_time: str = "",
    company: str = "",
    reason: str = "",
    approver_user_ids: list[str] | None = None,
    actioner_field: str = "actionerUserIds",
    corp_id: str = "",
    duration_hour: float = 0.0,
    duration_day: float = 0.0,
    skip_target_select: bool = False,
    extra_form_values: dict | None = None,
    confirmed: bool = False,
) -> dict:
    """提交钉钉请假审批（DDHolidayField 套件）。

    参数：
        originator_user_id: 发起人钉钉 userId。
        dept_id: 发起人部门 ID，默认 1。
        process_code: 请假模板 processCode；留空时按 template_keyword 自动查找。
        template_keyword: 自动查找模板时的名称关键词，默认“请假”。
        leave_name / leave_code: 假期类型名称或 leaveCode，二选一。
        start_time / end_time: 起止时间，格式随假期单位：
            hour/halfHour/limitHour: yyyy-MM-dd HH:mm
            day: yyyy-MM-dd
            halfDay: yyyy-MM-dd 上午/下午
        company: 所属公司，必须命中模板下拉选项。
        reason: 请假事由。
        approver_user_ids: 自选审批人 userId 列表；为空且 forecast 返回必选
            自选节点时，工具返回 need_approver 和候选人。
        actioner_field: 公开 API 用 actionerUserIds（默认）；
            dws 网关用 actionerStaffIds。
        corp_id: 企业 CorpId；留空时从模板 submitUrl 自动提取。
        duration_hour / duration_day: 服务端时长不可用时的测试兜底，正式环境不要用。
        skip_target_select: 为 true 时不提交 targetSelectActioners，
            先只创建表单，审批人后续在钉钉客户端手动选择。
        extra_form_values: 额外表单字段，按控件 label 传值。
        confirmed: false 时只预检并返回 confirm；true 时真正创建。

    返回：
        统一 dict，关键字段：
            success / stage / message
            stage 取值：
                need_template / need_leave_type / need_company /
                need_form_values / need_time / need_duration_permission /
                need_approver / unsupported / confirm / submitted / failed
            instanceId（submitted 时）
            formComponentValues / targetSelectActioners / forecast / createError
    """
    return submit_take_a_leave(
        originator_user_id=originator_user_id,
        dept_id=dept_id,
        process_code=process_code,
        template_keyword=template_keyword,
        leave_name=leave_name,
        leave_code=leave_code,
        start_time=start_time,
        end_time=end_time,
        company=company,
        reason=reason,
        approver_user_ids=approver_user_ids,
        actioner_field=actioner_field,
        corp_id=corp_id,
        duration_hour=duration_hour,
        duration_day=duration_day,
        skip_target_select=skip_target_select,
        extra_form_values=extra_form_values,
        confirmed=confirmed,
    )


# ============================================================
# 本地测试
# ============================================================

def parse_test_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "钉钉请假 MCP 工具本地测试。"
            "默认只读；--execute --yes 才真实创建审批单；"
            "--serve 启动 MCP Server。"
        )
    )

    parser.add_argument("--serve", action="store_true", help="启动 MCP stdio Server")
    parser.add_argument("--user-id", default=DEFAULT_USER_ID)
    parser.add_argument("--dept-id", type=int, default=DEFAULT_DEPT_ID)
    parser.add_argument("--process-code", default=DEFAULT_PROCESS_CODE)
    parser.add_argument("--template-keyword", default=DEFAULT_TEMPLATE_KEYWORD)
    parser.add_argument("--leave-name", default=DEFAULT_LEAVE_NAME)
    parser.add_argument("--leave-code", default="")
    parser.add_argument("--company", default=DEFAULT_COMPANY)
    parser.add_argument("--reason", default=DEFAULT_REASON)
    parser.add_argument("--approver-user-ids", default="")
    parser.add_argument(
        "--actioner-field",
        choices=("actionerUserIds", "actionerStaffIds"),
        default="actionerUserIds",
    )
    parser.add_argument("--start", default="")
    parser.add_argument("--end", default="")
    parser.add_argument("--corp-id", default=os.getenv("DINGTALK_CORP_ID", "").strip())
    parser.add_argument("--duration-hour", type=float, default=0.0)
    parser.add_argument("--duration-day", type=float, default=0.0)
    parser.add_argument("--skip-approver", action="store_true")
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--yes", action="store_true")
    parser.add_argument("--no-prompt", action="store_true")

    return parser.parse_args(argv)


def print_approvers(candidates: list[dict]) -> None:
    print()
    print(f"可选审批人（共 {len(candidates)} 个）：")

    for index, item in enumerate(candidates, start=1):
        tags = []

        if item.get("admin"):
            tags.append("管理员")
        if item.get("leader"):
            tags.append("主管")

        tag = f" [{'/'.join(tags)}]" if tags else ""
        print(
            f"  {index}. {item.get('name') or '(未知姓名)'} | "
            f"{item.get('deptName') or '-'} | "
            f"userId={item.get('userId')}{tag}"
        )


def choose_approvers(candidates: list[dict]) -> list[str]:
    print_approvers(candidates)

    try:
        raw = input("请输入审批人编号（逗号分隔，回车跳过）：").strip()
    except EOFError:
        return []

    selected: list[str] = []

    for part in re.split(r"[,，\s]+", raw):
        if not part:
            continue

        try:
            index = int(part)
        except ValueError:
            continue

        if 1 <= index <= len(candidates):
            user_id = str(candidates[index - 1]["userId"])

            if user_id not in selected:
                selected.append(user_id)

    return selected


def main(argv: list[str] | None = None) -> int:
    configure_console_utf8()
    args = parse_test_args(argv or sys.argv[1:])

    if args.serve:
        mcp.run(transport="stdio")
        return 0

    approver_ids = [
        part.strip()
        for part in re.split(r"[,，\s]+", args.approver_user_ids)
        if part.strip()
    ]

    common = dict(
        originator_user_id=args.user_id,
        dept_id=args.dept_id,
        process_code=args.process_code,
        template_keyword=args.template_keyword,
        leave_name=args.leave_name,
        leave_code=args.leave_code,
        start_time=args.start,
        end_time=args.end,
        company=args.company,
        reason=args.reason,
        approver_user_ids=approver_ids or None,
        actioner_field=args.actioner_field,
        corp_id=args.corp_id,
        duration_hour=args.duration_hour,
        duration_day=args.duration_day,
        skip_target_select=bool(args.skip_approver),
    )

    result = submit_take_a_leave(confirmed=False, **common)
    stage = result.get("stage")

    if stage == "need_time":
        suggested = result.get("suggested") or {}
        common["start_time"] = suggested.get("start_time") or ""
        common["end_time"] = suggested.get("end_time") or ""

        if common["start_time"] and common["end_time"]:
            result = submit_take_a_leave(confirmed=False, **common)
            stage = result.get("stage")

    if stage == "need_approver":
        candidates = result.get("approverCandidates") or []

        if args.no_prompt:
            print(json.dumps(result, ensure_ascii=False, indent=2))
            print("\n请用 --approver-user-ids 指定审批人后重跑。")
            return 0

        selected = choose_approvers(candidates)

        if not selected:
            print(json.dumps(result, ensure_ascii=False, indent=2))
            print("\n未选择审批人，已停止。")
            return 0

        common["approver_user_ids"] = selected
        result = submit_take_a_leave(confirmed=False, **common)
        stage = result.get("stage")

    if stage == "confirm" and args.execute:
        if not args.yes:
            print(json.dumps(result, ensure_ascii=False, indent=2))
            print("\n已指定 --execute，但缺少 --yes，未创建审批单。")
            return 0

        result = submit_take_a_leave(confirmed=True, **common)

    print(json.dumps(result, ensure_ascii=False, indent=2))

    if result.get("stage") == "submitted":
        print()
        print(f"创建成功，instanceId={result.get('instanceId')}")

        detail = result.get("instanceDetail") or {}
        tasks = detail.get("tasks") or []

        if tasks:
            print("审批任务：")

            for task in tasks:
                print(
                    f"  - {task.get('taskGroupName') or '审批'} | "
                    f"userId={task.get('userId') or ''} | "
                    f"taskId={task.get('taskId') or ''} | "
                    f"status={task.get('status') or ''}"
                )
        else:
            print("暂未查到审批任务；如模板含自选节点，请到钉钉客户端处理。")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
