#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""钉钉“付款申请”审批 MCP Server（dingtalk.businessFinance.payment 套件 + 收款账号）。

对外提供三个工具：
    dingtalk_get_payment_request_form
        扫描“付款申请”模板，返回表单结构（控件、必填项、选项、付款套件子控件）。

    dingtalk_submit_payment_request
        预检并提交“付款申请”审批实例。
        默认 confirmed=False 只做预检，confirmed=True 才真实创建。

    dingtalk_scan_payment_request_approvers
        扫描企业部门/成员，返回可选审批人候选（供自选审批人节点选择）。

命令行交互测试：
    # 默认：扫描表单 -> 终端填写 -> 预检 -> 询问后真实提交
    python dingtalk_payment_request_mcp.py

    # 只预检，不创建审批单
    python dingtalk_payment_request_mcp.py --precheck-only

    # 预检通过后直接提交，不再询问 y
    python dingtalk_payment_request_mcp.py --yes

    # 作为 MCP Server 启动（stdio，供外部 Agent 调用）
    python dingtalk_payment_request_mcp.py --serve

凭证：
    优先读取环境变量：
        DINGTALK_CLIENT_ID
        DINGTALK_CLIENT_SECRET
    也支持从以下 .env 读取：
        D:\\Agent\\Datasets\\User_Accounts\\.env
        smallest_datasets/User_Accounts/.env
        Agent_Harness/Agent/.env
        当前目录 .env
"""

from __future__ import annotations

import argparse
import copy
import json
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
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

DEFAULT_PROCESS_CODE = "PROC-B4B47151-BA31-40C8-8086-0C91952E3F47"
DEFAULT_TEMPLATE_KEYWORD = "付款申请"
DEFAULT_USER_ID = "025861424151672834"
DEFAULT_DEPT_ID = 1

PAYMENT_SUITE_BIZTYPE = "dingtalk.businessFinance.payment"

FILE_DIR = Path(__file__).resolve().parent
REPO_ROOT = FILE_DIR.parent.parent

# 扫描部门/成员时的单请求超时，避免个别慢请求拖住整个扫描
SCAN_TIMEOUT = 12
SCAN_WORKERS = 5

COMPANY_LABEL_HINTS = ("所属公司", "公司")
REASON_LABEL_HINTS = ("事由", "理由", "原因")
RECIPIENT_NAME_HINTS = ("收款人", "收款方", "支付对象")
PAYMENT_METHOD_HINTS = ("付款方式", "支付方式")

# 付款套件子控件：bizAlias -> 内部角色名
SUITE_ALIAS_ROLES = {
    "occurDate": "occurDate",
    "paymentType": "paymentType",
    "paymentMoney": "paymentMoney",
    "principal": "principal",
    "electronicInvoice": "electronicInvoice",
    "paymentAttachement": "suiteAttachment",
    "paymentAttachment": "suiteAttachment",
    "remark": "suiteRemark",
    "project": "project",
    "customer": "customer",
    "supplier": "supplier",
    "paymentAccount": "paymentAccount",
    "systemParam": "",
}

# 付款套件子控件：label 兜底 -> 内部角色名
SUITE_LABEL_ROLES = {
    "预计付款日期": "occurDate",
    "支出类别": "paymentType",
    "付款总额": "paymentMoney",
    "归属人": "principal",
    "电子发票": "electronicInvoice",
    "附件": "suiteAttachment",
    "备注": "suiteRemark",
    "项目": "project",
    "客户": "customer",
    "供应商": "supplier",
    "企业账户": "paymentAccount",
}

# 角色 -> submit 工具参数名
ROLE_PARAMS = {
    "company": "company",
    "reason": "reason",
    "hopeDate": "hope_payment_date",
    "recipientName": "recipient_name",
    "paymentMethod": "payment_method",
    "recipientAccount": "recipient_account",
    "topAttachment": "attachment_values",
    "topRemark": "remark",
    "relate": None,
    "occurDate": "expected_payment_date",
    "paymentType": "payment_type",
    "paymentMoney": "payment_money",
    "principal": "principal_user_ids",
    "electronicInvoice": None,
    "suiteAttachment": "suite_attachment_values",
    "suiteRemark": "suite_remark",
    "project": "project",
    "customer": "customer",
    "supplier": "supplier",
    "paymentAccount": None,
}

PROMPTABLE_COMPONENTS = {
    "TextField",
    "TextareaField",
    "DDSelectField",
    "MoneyField",
    "DDDateField",
    "DDDateRangeField",
    "InnerContactField",
    "RecipientAccountField",
}

# 选填且未填值时可安全补空字符串的简单控件
SIMPLE_EMPTY_COMPONENTS = {
    "TextField",
    "TextareaField",
    "DDSelectField",
    "DDMultiSelectField",
    "MoneyField",
    "NumberField",
    "DDDateField",
    "DDDateRangeField",
}

# ============================================================
# 硬编码测试数据（--yes 直接使用，对应上次终端测试输入的值）
# ============================================================

TEST_DEFAULT_VALUES: dict[str, Any] = {
    "company": "安徽四周围智能装备制造有限公司",
    "reason": "测试",
    "expected_payment_date": "2026-12-25",
    "payment_money": "1",
    "principal_user_ids": ["025861424151672834"],
    "recipient_name": "刘博",
    "recipient_account": {
        "identityType": "BANKCARD",
        "name": "刘博",
        "cardNo": "123456789",
    },
}

# 角色 -> 默认值（终端交互模式下直接回车即采用）
TEST_DEFAULT_BY_ROLE: dict[str, Any] = {
    "company": TEST_DEFAULT_VALUES["company"],
    "reason": TEST_DEFAULT_VALUES["reason"],
    "occurDate": TEST_DEFAULT_VALUES["expected_payment_date"],
    "paymentMoney": TEST_DEFAULT_VALUES["payment_money"],
    "principal": TEST_DEFAULT_VALUES["principal_user_ids"],
    "recipientName": TEST_DEFAULT_VALUES["recipient_name"],
    "recipientAccount": TEST_DEFAULT_VALUES["recipient_account"],
}

# 收款账号控件（RecipientAccountField）公开资料没有稳定提交格式。
# 上次纯文本 "123456789" 返回 400 formConverterError（失败控件：收款账号）。
# --yes 测试模式会在“失败控件=收款账号”时依次尝试下面这些候选格式，
# 第一次成功即停止：校验失败不会创建审批单，成功只会创建一条。
RECIPIENT_ACCOUNT_TEST_VARIANTS: list[dict[str, Any]] = [
    {
        "label": "JSON BANKCARD(完整)",
        "value": {
            "identityType": "BANKCARD",
            "name": "刘博",
            "cardNo": "123456789",
            "logonId": "",
        },
    },
    {
        "label": "JSON BANKCARD(精简)",
        "value": {
            "identityType": "BANKCARD",
            "name": "刘博",
            "cardNo": "123456789",
        },
    },
    {
        "label": "JSON BANK_CARD",
        "value": {
            "identityType": "BANK_CARD",
            "name": "刘博",
            "cardNo": "123456789",
        },
    },
    {
        "label": "JSON BANK_ACCOUNT",
        "value": {
            "identityType": "BANK_ACCOUNT",
            "name": "刘博",
            "cardNo": "123456789",
        },
    },
    {
        "label": "JSON PERSONAL_BANK_CARD",
        "value": {
            "identityType": "PERSONAL_BANK_CARD",
            "name": "刘博",
            "cardNo": "123456789",
        },
    },
    {
        "label": "JSON ALIPAY_ACCOUNT",
        "value": {
            "identityType": "ALIPAY_ACCOUNT",
            "name": "刘博",
            "logonId": "123456789",
        },
    },
    {
        "label": "JSON BANK(类型值简写)",
        "value": {
            "identityType": "BANK",
            "name": "刘博",
            "cardNo": "123456789",
        },
    },
    {
        "label": "JSON BANKCARD(去掉 componentType)",
        "value": {
            "__value__": {
                "identityType": "BANKCARD",
                "name": "刘博",
                "cardNo": "123456789",
            },
            "__omit_component_type__": True,
        },
    },
    {
        "label": "纯文本 123456789(去掉 componentType)",
        "value": {
            "__value__": "123456789",
            "__omit_component_type__": True,
        },
    },
    {
        "label": "value=刘博 + extValue JSON",
        "value": {
            "__value__": "刘博",
            "__extValue__": {
                "identityType": "BANKCARD",
                "name": "刘博",
                "cardNo": "123456789",
            },
        },
    },
    {
        "label": "value=123456789 + extValue JSON",
        "value": {
            "__value__": "123456789",
            "__extValue__": {
                "identityType": "BANKCARD",
                "name": "刘博",
                "cardNo": "123456789",
            },
        },
    },
    {
        "label": "JSON 数组包裹",
        "value": [
            {
                "identityType": "BANKCARD",
                "name": "刘博",
                "cardNo": "123456789",
            }
        ],
    },
    {
        "label": "accountType/accountName/accountNo JSON",
        "value": {
            "accountType": "BANKCARD",
            "accountName": "刘博",
            "accountNo": "123456789",
        },
    },
]

_MISSING = object()

mcp = FastMCP("dingtalk-payment-request")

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


def option_text(option: dict) -> str:
    value = option_value(option)

    if value:
        return value

    raw = option.get("raw")

    if raw not in (None, ""):
        return str(raw)

    return ""


def walk_controls(items: Any):
    for item in items or []:
        if not isinstance(item, dict):
            continue

        yield item
        yield from walk_controls(item.get("children") or [])


def _is_empty(value: Any) -> bool:
    return value is None or value == "" or value == [] or value == {}


def _json_compact(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def normalize_id_list(value: Any) -> list[str]:
    if isinstance(value, (list, tuple)):
        return [str(item).strip() for item in value if str(item).strip()]

    text = str(value or "").replace("，", ",")
    return [part.strip() for part in text.split(",") if part.strip()]


def java_pattern_to_strftime(pattern: str) -> str:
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


def normalize_date_value(value: Any, props: dict) -> str:
    fmt = str(props.get("format") or "").strip()
    unit = str(props.get("unit") or "").strip()

    if not fmt:
        fmt = "yyyy-MM-dd HH:mm" if unit in ("小时", "hour", "hours") else "yyyy-MM-dd"

    text = str(value or "").strip()

    if not text:
        raise ValueError("时间不能为空")

    pyfmt = java_pattern_to_strftime(fmt)
    parse_formats = (
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d %H:%M",
        "%Y-%m-%d",
        "%Y/%m/%d %H:%M:%S",
        "%Y/%m/%d %H:%M",
        "%Y/%m/%d",
        "%Y%m%d",
    )

    for parse_format in parse_formats:
        try:
            parsed = datetime.strptime(text, parse_format)
            return parsed.strftime(pyfmt)
        except ValueError:
            continue

    raise ValueError(f"时间格式无法识别：{text}（应为 {fmt}）")


_RMB_DIGITS = "零壹贰叁肆伍陆柒捌玖"
_RMB_UNITS = [
    "", "拾", "佰", "仟", "万", "拾", "佰", "仟", "亿", "拾", "佰", "仟", "万亿",
]


def _int_to_chinese(value: int) -> str:
    if value == 0:
        return "零"

    text = str(value)
    length = len(text)
    result = ""
    zero_flag = False

    for index, char in enumerate(text):
        digit = int(char)
        position = length - index - 1

        if digit == 0:
            zero_flag = True
            continue

        if zero_flag and result:
            result += "零"

        zero_flag = False
        unit = _RMB_UNITS[position] if position < len(_RMB_UNITS) else ""
        result += _RMB_DIGITS[digit] + unit

    return result


def rmb_upper(value: Any) -> str:
    """把金额转成人民币大写，例如 123.01 -> 壹佰贰拾叁元零壹分。"""
    try:
        amount = Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    except (InvalidOperation, ValueError, TypeError):
        return ""

    if amount < 0:
        return "负" + rmb_upper(-amount)

    if amount == 0:
        return "零元整"

    cents = int((amount * 100).to_integral_value(rounding=ROUND_HALF_UP))
    yuan, jiao, fen = cents // 100, (cents // 10) % 10, cents % 10

    parts: list[str] = []

    if yuan > 0:
        parts.append(_int_to_chinese(yuan) + "元")

    if jiao == 0 and fen == 0:
        parts.append("整")
    else:
        if jiao > 0:
            parts.append(_RMB_DIGITS[jiao] + "角")
        elif yuan > 0 and fen > 0:
            parts.append("零")

        if fen > 0:
            parts.append(_RMB_DIGITS[fen] + "分")
        elif jiao > 0:
            parts.append("整")

    return "".join(parts)


def normalize_money(value: Any) -> str:
    text = str(value).strip().replace(",", "")

    try:
        amount = Decimal(text)
    except (InvalidOperation, ValueError):
        raise ValueError(f"金额格式不正确：{value}")

    if amount <= 0:
        raise ValueError("金额必须大于 0")

    return format(amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP), "f")


def serialize_recipient_account(value: Any) -> str:
    """把收款账号控件值序列化成字符串。

    支持直接传 dict/list，或已经是 JSON 的字符串；纯文本则原样传递。
    """
    if isinstance(value, (dict, list)):
        return _json_compact(value)

    text = str(value or "").strip()

    if not text:
        return ""

    if text[0] in "{[":
        try:
            return _json_compact(json.loads(text))
        except json.JSONDecodeError:
            return text

    return text


def make_json_array_string(value: Any) -> str:
    if isinstance(value, str):
        text = value.strip()

        if text.startswith("["):
            try:
                return _json_compact(json.loads(text))
            except json.JSONDecodeError:
                return text

        return _json_compact([text])

    if isinstance(value, (list, tuple)):
        return _json_compact(list(value))

    if isinstance(value, dict):
        return _json_compact([value])

    return _json_compact([str(value)])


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


# ============================================================
# 凭证 / HTTP 客户端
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


def find_template_url(
    client: DingTalkClient,
    user_id: str,
    process_code: str,
) -> str:
    try:
        for template in list_templates(client, user_id, ""):
            if template.get("processCode") == process_code:
                return template.get("url") or ""
    except Exception:
        pass

    return ""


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


def control_props(control: dict | None) -> dict:
    if not isinstance(control, dict):
        return {}

    props = control.get("props")
    return props if isinstance(props, dict) else {}


def normalize_control(raw: Any, include_raw: bool = False) -> dict[str, Any]:
    """把钉钉 schema 控件归一化成固定结构，方便终端阅读和 Agent 使用。"""
    if not isinstance(raw, dict):
        result: dict[str, Any] = {"componentName": ""}
        if include_raw:
            result["raw"] = raw
        return result

    props = control_props(raw)
    option_items = parse_option_objects(props)
    options = [option_text(option) for option in option_items]
    options = [option for option in options if option]

    result: dict[str, Any] = {
        "componentName": str(raw.get("componentName") or ""),
        "id": str(props.get("id") or ""),
        "label": label_text(props),
        "bizAlias": str(props.get("bizAlias") or ""),
        "bizType": str(props.get("bizType") or ""),
        "required": bool(props.get("required", False)),
        "placeholder": str(props.get("placeholder") or ""),
        "options": options,
        "optionItems": option_items,
        "unit": str(props.get("unit") or ""),
        "format": str(props.get("format") or ""),
    }

    if str(raw.get("componentName") or "") == "DDBizSuite":
        result["extract"] = bool(props.get("extract", False))
        result["childFieldVisible"] = props.get("childFieldVisible") or {}

    children = raw.get("children")

    if isinstance(children, list) and children:
        result["children"] = [
            normalize_control(child, include_raw=include_raw)
            for child in children
        ]

    if include_raw:
        result["raw"] = raw

    return result


def extract_payment_info(
    schema_payload: dict,
    fallback_process_code: str,
) -> dict | None:
    """从表单 schema 中识别付款申请套件及其关键控件。"""
    result = schema_payload.get("result")

    if not isinstance(result, dict):
        return None

    schema_content = result.get("schemaContent")

    if not isinstance(schema_content, dict):
        schema_content = {}

    items = schema_content.get("items") or []

    if not isinstance(items, list):
        items = []

    suite = None

    for control in walk_controls(items):
        if control.get("componentName") != "DDBizSuite":
            continue

        props = control_props(control)

        if str(props.get("bizType") or "") == PAYMENT_SUITE_BIZTYPE:
            suite = control
            break

    if suite is None:
        return None

    suite_props = control_props(suite)
    children = suite.get("children") or []

    if not isinstance(children, list):
        children = []

    roles: dict[str, dict] = {}

    # 1) 付款套件子控件：按 bizAlias / label 识别
    for child in children:
        if not isinstance(child, dict):
            continue

        props = control_props(child)
        alias = str(props.get("bizAlias") or "").strip()
        label = label_text(props)

        role = None

        if alias in SUITE_ALIAS_ROLES:
            role = SUITE_ALIAS_ROLES[alias]
        elif label in SUITE_LABEL_ROLES:
            role = SUITE_LABEL_ROLES[label]

        if role and role not in roles:
            roles[role] = child

    # 2) 顶层控件
    for control in items:
        if not isinstance(control, dict):
            continue

        component = str(control.get("componentName") or "")
        props = control_props(control)
        label = label_text(props)

        if component == "DDBizSuite" and str(props.get("bizType") or "") == PAYMENT_SUITE_BIZTYPE:
            continue

        if component == "RecipientAccountField":
            roles.setdefault("recipientAccount", control)
        elif component == "DDSelectField":
            if any(hint in label for hint in PAYMENT_METHOD_HINTS):
                roles.setdefault("paymentMethod", control)
            elif any(hint in label for hint in COMPANY_LABEL_HINTS):
                roles.setdefault("company", control)
        elif component in ("TextareaField", "TextField"):
            if any(hint in label for hint in REASON_LABEL_HINTS):
                roles.setdefault("reason", control)
            elif component == "TextField" and any(
                hint in label for hint in RECIPIENT_NAME_HINTS
            ):
                roles.setdefault("recipientName", control)
            elif "备注" in label:
                roles.setdefault("topRemark", control)
        elif component == "DDDateField":
            roles.setdefault("hopeDate", control)
        elif component == "DDAttachment":
            roles.setdefault("topAttachment", control)
        elif component == "RelateField":
            roles.setdefault("relate", control)

    return {
        "processCode": str(result.get("formCode") or fallback_process_code),
        "formName": str(result.get("name") or ""),
        "memo": str(result.get("memo") or ""),
        "status": str(result.get("status") or ""),
        "icon": str(result.get("icon") or ""),
        "creatorUserId": str(result.get("creatorUserId") or ""),
        "gmtCreate": str(result.get("gmtCreate") or ""),
        "gmtModified": str(result.get("gmtModified") or ""),
        "formCode": str(result.get("formCode") or ""),
        "formUuid": str(result.get("formUuid") or ""),
        "appUuid": str(result.get("appUuid") or ""),
        "schemaTitle": str(schema_content.get("title") or ""),
        "items": items,
        "suite": suite,
        "suiteProps": suite_props,
        "suiteChildren": children,
        "roles": roles,
    }


def iter_all_controls(info: dict) -> Any:
    """按 schema 顺序遍历顶层控件与套件子控件（顶层在前、子控件随后）。"""
    for item in info.get("items") or []:
        if not isinstance(item, dict):
            continue

        yield item

        for child in walk_controls(item.get("children") or []):
            yield child


def fillable_fields(info: dict) -> list[dict[str, Any]]:
    """返回可在终端/MCP 工具中直接填写的字段描述列表。"""
    role_by_id = {
        id(control): role
        for role, control in (info.get("roles") or {}).items()
        if control is not None
    }

    ordered: list[tuple[dict, bool]] = []

    for item in info.get("items") or []:
        if not isinstance(item, dict):
            continue

        component = str(item.get("componentName") or "")
        props = control_props(item)

        if component == "DDBizSuite" and str(props.get("bizType") or "") == PAYMENT_SUITE_BIZTYPE:
            for child in item.get("children") or []:
                if isinstance(child, dict):
                    ordered.append((child, True))
        else:
            ordered.append((item, False))

    fields: list[dict[str, Any]] = []

    for control, in_suite in ordered:
        component = str(control.get("componentName") or "")

        if component == "TextNote":
            continue

        role = role_by_id.get(id(control))

        if role is None:
            continue

        props = control_props(control)
        options = [option_text(option) for option in parse_option_objects(props)]
        options = [option for option in options if option]
        param = ROLE_PARAMS.get(role)

        fields.append(
            {
                "role": role,
                "param": param,
                "label": label_text(props) or component,
                "componentName": component,
                "id": str(props.get("id") or ""),
                "bizAlias": str(props.get("bizAlias") or ""),
                "required": bool(props.get("required", False)),
                "inSuite": in_suite,
                "options": options,
                "format": str(props.get("format") or ""),
                "unit": str(props.get("unit") or ""),
                "promptable": (
                    component in PROMPTABLE_COMPONENTS and bool(param)
                ),
            }
        )

    return fields


def get_payment_request_form(
    process_code: str = "",
    template_keyword: str = DEFAULT_TEMPLATE_KEYWORD,
    user_id: str = DEFAULT_USER_ID,
    include_raw: bool = False,
) -> dict[str, Any]:
    """扫描“付款申请”模板并返回完整表单结构。"""
    try:
        client = get_client()
    except Exception as exc:
        return {"success": False, "stage": "failed", "message": str(exc)}

    process_code = str(process_code or "").strip()
    template_url = ""

    try:
        if process_code:
            schema_payload = get_schema(client, process_code)
        else:
            templates = list_templates(client, user_id, template_keyword)
            candidates = [
                template for template in templates if template.get("processCode")
            ]

            if not candidates:
                return {
                    "success": False,
                    "stage": "need_template",
                    "message": f"没有找到名称包含“{template_keyword}”的审批模板。",
                    "templates": [],
                }

            if len(candidates) > 1:
                return {
                    "success": False,
                    "stage": "need_template",
                    "message": "找到多个匹配的审批模板，请指定 process_code。",
                    "templates": candidates,
                }

            process_code = candidates[0]["processCode"]
            template_url = candidates[0].get("url") or ""
            schema_payload = get_schema(client, process_code)
    except Exception as exc:
        return {"success": False, "stage": "failed", "message": str(exc)}

    info = extract_payment_info(schema_payload, process_code)

    if info is None:
        return {
            "success": False,
            "stage": "unsupported",
            "processCode": process_code,
            "message": "模板中没有 dingtalk.businessFinance.payment 付款套件。",
        }

    info["processCode"] = process_code

    if not template_url:
        template_url = find_template_url(client, user_id, process_code)

    controls = [
        normalize_control(item, include_raw=include_raw)
        for item in info["items"]
        if isinstance(item, dict)
    ]

    required_fields: list[str] = []

    for control in walk_controls(info["items"]):
        component = str(control.get("componentName") or "")
        props = control_props(control)

        if component in ("TextNote", "DDBizSuite"):
            continue

        if bool(props.get("required", False)):
            required_fields.append(label_text(props) or component)

    fields = fillable_fields(info)

    recipient_account_control = None

    for item in fields:
        if item.get("role") == "recipientAccount":
            recipient_account_control = {
                "label": item["label"],
                "id": item["id"],
                "componentName": item["componentName"],
                "required": item["required"],
                "note": (
                    "收款账号控件（RecipientAccountField）公开文档没有给出稳定 value 示例；"
                    "可传 JSON 对象/JSON 字符串，常见字段：identityType / name / cardNo / logonId。"
                ),
            }
            break

    return {
        "success": True,
        "stage": "form",
        "processCode": process_code,
        "formName": info["formName"],
        "memo": info["memo"],
        "status": info["status"],
        "icon": info["icon"],
        "creatorUserId": info["creatorUserId"],
        "gmtCreate": info["gmtCreate"],
        "gmtModified": info["gmtModified"],
        "formCode": info["formCode"],
        "formUuid": info["formUuid"],
        "appUuid": info["appUuid"],
        "schemaTitle": info["schemaTitle"],
        "templateUrl": template_url,
        "corpId": extract_corp_id(template_url),
        "controlCount": len(controls),
        "controls": controls,
        "paymentSuite": {
            "componentName": "DDBizSuite",
            "id": str(info["suiteProps"].get("id") or ""),
            "bizType": PAYMENT_SUITE_BIZTYPE,
            "extract": bool(info["suiteProps"].get("extract", False)),
            "children": [
                normalize_control(child, include_raw=include_raw)
                for child in info["suiteChildren"]
                if isinstance(child, dict)
            ],
        },
        "fillableFields": fields,
        "requiredFields": required_fields,
        "recipientAccountControl": recipient_account_control,
        "notes": [
            "fillableFields 中按 schema 顺序列出可填写字段；param 为提交工具参数名。",
            "“付款总额”属于付款套件子控件（bizAlias=paymentMoney），提交时会按 extract=true 展平。",
        ],
    }


# ============================================================
# 业务接口：forecast / 审批人 / 创建 / 回读 / 联系人
# ============================================================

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
# 部门 / 成员扫描（审批人候选）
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


def scan_payment_request_approvers(
    root_dept_id: int = DEFAULT_DEPT_ID,
    limit: int = 200,
    keyword: str = "",
) -> dict[str, Any]:
    try:
        client = get_client()
        candidates = scan_company_directory(
            client,
            int(root_dept_id),
            limit=int(limit),
        )
    except Exception as exc:
        return {"success": False, "message": str(exc)}

    keyword = str(keyword or "").strip().casefold()

    if keyword:
        candidates = [
            item
            for item in candidates
            if keyword in str(item.get("name") or "").casefold()
            or keyword in str(item.get("deptName") or "").casefold()
            or keyword in str(item.get("userId") or "").casefold()
        ]

    return {
        "success": True,
        "count": len(candidates),
        "rootDeptId": int(root_dept_id),
        "limit": int(limit),
        "approvers": candidates,
    }


# ============================================================
# 表单值组装
# ============================================================

def build_control_entry(
    control: dict,
    value: Any,
    client: DingTalkClient,
) -> dict[str, Any] | None:
    """按控件类型把值组装成一条 formComponentValues 条目。"""
    component = str(control.get("componentName") or "")
    props = control_props(control)
    label = label_text(props)
    cid = str(props.get("id") or "")

    entry: dict[str, Any] = {
        "componentType": component,
        "id": cid,
        "name": label,
    }

    if component == "DDSelectField":
        text = str(value).strip()
        options = parse_option_objects(props)

        if options:
            matched = None

            for option in options:
                if text in (option_text(option), option_key(option)):
                    matched = option
                    break

            if matched is None:
                raise ValueError(
                    "单选值不合法，应为："
                    + " / ".join(
                        option for option in (option_text(o) for o in options) if option
                    )
                )

            display = option_text(matched) or text
            key = option_key(matched)
            ext: dict[str, Any] = {"label": display}

            if key:
                ext["key"] = key

            extension = matched.get("extension")

            if isinstance(extension, dict) and extension:
                ext["extension"] = extension

            entry["value"] = display
            entry["extValue"] = _json_compact(ext)
        else:
            entry["value"] = text

        return entry

    if component in ("TextField", "TextareaField"):
        entry["value"] = str(value)
        return entry

    if component == "MoneyField":
        amount = normalize_money(value)
        entry["value"] = amount

        if str(props.get("notUpper") or "") != "1":
            upper = rmb_upper(amount)

            if upper:
                entry["extValue"] = _json_compact({"upper": upper})

        return entry

    if component == "DDDateField":
        entry["value"] = normalize_date_value(value, props)
        return entry

    if component == "DDDateRangeField":
        items = value

        if not isinstance(items, (list, tuple)):
            items = [
                part.strip()
                for part in str(value).replace("，", ",").split(",")
                if part.strip()
            ]

        if len(items) != 2:
            raise ValueError("时间区间需要两个时间值")

        entry["value"] = _json_compact(
            [normalize_date_value(item, props) for item in items]
        )
        return entry

    if component == "NumberField":
        text = str(value).strip()

        try:
            Decimal(text)
        except (InvalidOperation, ValueError):
            raise ValueError(f"数字格式不正确：{value}")

        entry["value"] = text
        return entry

    if component == "InnerContactField":
        user_ids = normalize_id_list(value)

        if not user_ids:
            raise ValueError("联系人 userId 不能为空")

        ext_items = []

        for user_id in user_ids:
            contact = fetch_contact_user(client, user_id)
            ext_items.append(
                {
                    "emplId": user_id,
                    "name": contact.get("name") or "",
                    "avatar": "",
                    "itemId": user_id,
                }
            )

        entry["value"] = _json_compact(user_ids)
        entry["extValue"] = _json_compact(ext_items)
        return entry

    if component == "RecipientAccountField":
        # 测试候选格式可带 __value__ / __extValue__ / __omit_component_type__
        if isinstance(value, dict) and (
            "__value__" in value
            or "__extValue__" in value
            or "__omit_component_type__" in value
        ):
            raw_value = value.get("__value__", "")
            entry["value"] = serialize_recipient_account(raw_value)
            ext_value = value.get("__extValue__")

            if ext_value not in (None, ""):
                entry["extValue"] = (
                    ext_value
                    if isinstance(ext_value, str)
                    else _json_compact(ext_value)
                )

            if value.get("__omit_component_type__"):
                entry.pop("componentType", None)

            return entry

        entry["value"] = serialize_recipient_account(value)
        return entry

    if component in ("DDAttachment", "DDPhotoField"):
        entry["value"] = make_json_array_string(value)
        return entry

    if component == "DepartmentField":
        entry["value"] = _json_compact(normalize_id_list(value))
        return entry

    # CascadeField / InvoiceField / CommonField / RelateField 等复杂/可选控件
    if isinstance(value, (dict, list)):
        entry["value"] = _json_compact(value)
    else:
        entry["value"] = str(value)

    return entry


def _extra_lookup(
    extra: dict,
    control: dict,
    props: dict,
) -> tuple[Any, str | None]:
    """在 extra_form_values 中按 id / bizAlias / label 查找值。"""
    if not isinstance(extra, dict):
        return _MISSING, None

    candidates: list[str] = []

    for key in (
        props.get("id"),
        props.get("bizAlias"),
        label_text(props),
    ):
        if key not in (None, "") and str(key) in extra and str(key) not in candidates:
            candidates.append(str(key))

    for key in candidates:
        return extra[key], key

    return _MISSING, None


def build_payment_component_values(
    info: dict,
    role_values: dict[str, Any],
    extra: dict,
    client: DingTalkClient,
    include_empty_controls: bool,
) -> tuple[list[dict], list[dict], list[str]]:
    entries: list[dict] = []
    problems: list[dict] = []
    warnings: list[str] = []
    consumed_extra: set[str] = set()

    role_by_id = {
        id(control): role
        for role, control in (info.get("roles") or {}).items()
        if control is not None
    }

    ordered: list[tuple[dict, bool]] = []

    for item in info.get("items") or []:
        if not isinstance(item, dict):
            continue

        component = str(item.get("componentName") or "")
        props = control_props(item)

        if component == "DDBizSuite" and str(props.get("bizType") or "") == PAYMENT_SUITE_BIZTYPE:
            for child in item.get("children") or []:
                if isinstance(child, dict):
                    ordered.append((child, True))
        else:
            ordered.append((item, False))

    for control, _in_suite in ordered:
        component = str(control.get("componentName") or "")

        if component in ("TextNote", "DDBizSuite"):
            continue

        props = control_props(control)
        label = label_text(props)
        role = role_by_id.get(id(control))
        cid = str(props.get("id") or "")

        extra_value, extra_key = _extra_lookup(extra, control, props)

        if extra_key is not None:
            consumed_extra.add(extra_key)
            value = extra_value
        elif role is not None:
            value = role_values.get(role)
        else:
            value = None

        if _is_empty(value):
            # 无 label、无角色的隐藏子控件（如 systemParam）直接跳过
            if not label and role is None:
                continue

            if bool(props.get("required")):
                problems.append(
                    {
                        "control": label or component,
                        "componentName": component,
                        "bizType": str(props.get("bizType") or ""),
                        "reason": "缺少必填值",
                    }
                )
                continue

            if (
                include_empty_controls
                and label
                and component in SIMPLE_EMPTY_COMPONENTS
            ):
                entries.append(
                    {
                        "componentType": component,
                        "id": cid,
                        "name": label,
                        "value": "",
                    }
                )

            continue

        try:
            entry = build_control_entry(control, value, client)
        except Exception as exc:
            problems.append(
                {
                    "control": label or component,
                    "componentName": component,
                    "bizType": str(props.get("bizType") or ""),
                    "reason": str(exc),
                }
            )
            continue

        if entry is not None:
            entries.append(entry)

    # extra_form_values 中未匹配到控件的额外字段，按 name/value 追加
    for key, value in (extra or {}).items():
        if key in consumed_extra or _is_empty(value):
            continue

        entries.append(
            {
                "name": str(key),
                "value": value if isinstance(value, str) else _json_compact(value),
            }
        )

    return entries, problems, warnings


# ============================================================
# 提交工具实现
# ============================================================

def submit_payment_request(
    *,
    originator_user_id: str,
    dept_id: int = DEFAULT_DEPT_ID,
    process_code: str = "",
    template_keyword: str = DEFAULT_TEMPLATE_KEYWORD,
    company: str = "",
    reason: str = "",
    payment_money: Any = "",
    recipient_name: str = "",
    recipient_account: Any = None,
    expected_payment_date: str = "",
    hope_payment_date: str = "",
    payment_method: str = "",
    payment_type: str = "",
    principal_user_ids: list[str] | str | None = None,
    project: str = "",
    customer: str = "",
    supplier: str = "",
    suite_remark: str = "",
    remark: str = "",
    attachment_values: Any = None,
    suite_attachment_values: Any = None,
    approver_user_ids: list[str] | None = None,
    target_select_actioners: list[dict] | None = None,
    actioner_field: str = "actionerUserIds",
    skip_target_select: bool = False,
    include_empty_controls: bool = True,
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

    company = str(company or "").strip()
    reason = str(reason or "").strip()
    payment_money = str(payment_money if payment_money is not None else "").strip()
    recipient_name = str(recipient_name or "").strip()
    expected_payment_date = str(expected_payment_date or "").strip()
    hope_payment_date = str(hope_payment_date or "").strip()
    payment_method = str(payment_method or "").strip()
    payment_type = str(payment_type or "").strip()
    project = str(project or "").strip()
    customer = str(customer or "").strip()
    supplier = str(supplier or "").strip()
    suite_remark = str(suite_remark or "").strip()
    remark = str(remark or "").strip()

    if isinstance(recipient_account, str):
        recipient_account = recipient_account.strip()

    extra = extra_form_values if isinstance(extra_form_values, dict) else {}

    try:
        client = get_client()
    except Exception as exc:
        return {"success": False, "stage": "failed", "message": str(exc)}

    # 1. 模板定位
    process_code = str(process_code or "").strip()
    template_url = ""

    try:
        if process_code:
            schema_payload = get_schema(client, process_code)
            info = extract_payment_info(schema_payload, process_code)

            if info is None:
                return {
                    "success": False,
                    "stage": "unsupported",
                    "processCode": process_code,
                    "message": "模板中没有 dingtalk.businessFinance.payment 付款套件。",
                }
        else:
            templates = list_templates(
                client,
                originator_user_id,
                template_keyword,
            )
            candidates = [
                template for template in templates if template.get("processCode")
            ]

            if not candidates:
                return {
                    "success": False,
                    "stage": "need_template",
                    "message": f"没有找到名称包含“{template_keyword}”的审批模板。",
                    "templates": [],
                }

            if len(candidates) > 1:
                return {
                    "success": False,
                    "stage": "need_template",
                    "message": "找到多个匹配的审批模板，请指定 process_code。",
                    "templates": candidates,
                }

            process_code = candidates[0]["processCode"]
            template_url = candidates[0].get("url") or ""
            schema_payload = get_schema(client, process_code)
            info = extract_payment_info(schema_payload, process_code)

            if info is None:
                return {
                    "success": False,
                    "stage": "unsupported",
                    "processCode": process_code,
                    "message": "模板中没有 dingtalk.businessFinance.payment 付款套件。",
                }
    except Exception as exc:
        return {"success": False, "stage": "failed", "message": str(exc)}

    info["processCode"] = process_code

    if not template_url:
        template_url = find_template_url(client, originator_user_id, process_code)

    role_values: dict[str, Any] = {
        "company": company,
        "reason": reason,
        "hopeDate": hope_payment_date,
        "recipientName": recipient_name,
        "paymentMethod": payment_method,
        "recipientAccount": recipient_account,
        "topAttachment": attachment_values,
        "topRemark": remark,
        "relate": None,
        "occurDate": expected_payment_date,
        "paymentType": payment_type,
        "paymentMoney": payment_money,
        "principal": principal_user_ids,
        "electronicInvoice": None,
        "suiteAttachment": suite_attachment_values,
        "suiteRemark": suite_remark,
        "project": project,
        "customer": customer,
        "supplier": supplier,
        "paymentAccount": None,
    }

    role_by_id = {
        id(control): role
        for role, control in (info.get("roles") or {}).items()
        if control is not None
    }

    # 2. 所属公司校验
    company_control = (info.get("roles") or {}).get("company")

    if isinstance(company_control, dict):
        company_options = [
            option_text(option)
            for option in parse_option_objects(control_props(company_control))
        ]
        company_options = [option for option in company_options if option]

        if company_options:
            if not company:
                return {
                    "success": False,
                    "stage": "need_company",
                    "processCode": process_code,
                    "message": "请指定 company（所属公司）。",
                    "companies": company_options,
                }

            if company not in company_options:
                return {
                    "success": False,
                    "stage": "need_company",
                    "processCode": process_code,
                    "message": f"company={company!r} 不在可选范围内。",
                    "companies": company_options,
                }

    # 3. 必填值校验
    missing_controls: list[str] = []
    missing_options: dict[str, list[str]] = {}
    missing_roles: list[str] = []

    for control in iter_all_controls(info):
        component = str(control.get("componentName") or "")

        if component in ("TextNote", "DDBizSuite"):
            continue

        props = control_props(control)

        if not bool(props.get("required", False)):
            continue

        label = label_text(props) or component
        role = role_by_id.get(id(control))
        extra_value, extra_key = _extra_lookup(extra, control, props)

        if extra_key is not None:
            value = extra_value
        elif role is not None:
            value = role_values.get(role)
        else:
            value = None

        if _is_empty(value):
            missing_controls.append(label)

            if role:
                missing_roles.append(role)

            if component in ("DDSelectField", "DDMultiSelectField"):
                values = [
                    option_text(option)
                    for option in parse_option_objects(props)
                ]
                missing_options[label] = [item for item in values if item]

    if missing_controls:
        result: dict[str, Any] = {
            "success": False,
            "stage": "need_form_values",
            "processCode": process_code,
            "message": "缺少必填控件值。",
            "missingControls": missing_controls,
            "options": missing_options,
        }

        if "recipientAccount" in missing_roles:
            result["recipientAccountHint"] = (
                "收款账号为必填控件（RecipientAccountField）。"
                "可传 JSON 字符串/dict，常见字段 identityType / name / cardNo / logonId；"
                "也可用 extra_form_values 按控件 id 提供。"
            )

        return result

    # 4. 组装 formComponentValues
    entries, build_problems, warnings = build_payment_component_values(
        info=info,
        role_values=role_values,
        extra=extra,
        client=client,
        include_empty_controls=bool(include_empty_controls),
    )

    if build_problems:
        return {
            "success": False,
            "stage": "need_form_values",
            "processCode": process_code,
            "message": "表单值校验未通过。",
            "reasons": build_problems,
            "warnings": warnings,
        }

    # 5. forecast：检查是否必须选择自选审批人
    forecast_result, forecast_error = forecast_workflow(
        client,
        process_code,
        int(dept_id),
        originator_user_id,
        entries,
    )

    target_nodes: list[dict] = []

    if forecast_result is not None:
        target_nodes = required_target_select_nodes(forecast_result)

    # 6. 自选审批人
    if target_select_actioners is not None:
        target_select_actioners = [
            item for item in target_select_actioners if isinstance(item, dict)
        ] or None

    if skip_target_select:
        target_select_actioners = None
        approver_user_ids = []
    elif target_nodes and not target_select_actioners and not approver_user_ids:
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
            try:
                candidates = scan_company_directory(
                    client,
                    int(dept_id),
                    limit=200,
                )
            except Exception:
                candidates = []

        return {
            "success": False,
            "stage": "need_approver",
            "processCode": process_code,
            "message": "该付款申请模板需要选择自选审批人，请提供 approver_user_ids。",
            "targetSelectNodes": target_nodes,
            "approverCandidates": candidates,
        }
    elif target_nodes and approver_user_ids and not target_select_actioners:
        target_select_actioners = []

        for node in target_nodes:
            allowed_multi = bool(node.get("allowedMulti", True))
            user_ids = approver_user_ids

            if not allowed_multi and len(user_ids) > 1:
                user_ids = user_ids[:1]

            target_select_actioners.append(
                {
                    "actionerKey": node["actorKey"],
                    actioner_field: user_ids,
                }
            )

    create_payload: dict[str, Any] = {
        "processCode": process_code,
        "originatorUserId": originator_user_id,
        "deptId": int(dept_id),
        "formComponentValues": entries,
    }

    if target_select_actioners:
        create_payload["targetSelectActioners"] = target_select_actioners

    summary = {
        "processCode": process_code,
        "formName": info["formName"],
        "company": company,
        "reason": reason,
        "paymentMoney": payment_money,
        "recipientName": recipient_name,
        "recipientAccount": recipient_account,
        "expectedPaymentDate": expected_payment_date,
        "hopePaymentDate": hope_payment_date,
        "paymentMethod": payment_method,
        "targetSelectNodes": target_nodes,
        "targetSelectActioners": target_select_actioners,
        "skipTargetSelect": bool(skip_target_select),
        "formComponentValues": entries,
        "forecast": forecast_result,
        "forecastError": forecast_error,
        "templateUrl": template_url,
        "warnings": warnings,
        "note": "创建后请在钉钉客户端确认审批进度。",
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
            "message": "创建付款申请审批实例失败。",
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
        "message": "付款申请审批实例已创建。",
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


# ============================================================
# MCP 工具
# ============================================================

@mcp.tool()
def dingtalk_get_payment_request_form(
    process_code: str = "",
    template_keyword: str = DEFAULT_TEMPLATE_KEYWORD,
    user_id: str = DEFAULT_USER_ID,
    include_raw: bool = False,
) -> dict[str, Any]:
    """扫描钉钉“付款申请”模板，返回表单样式（控件结构）。

    参数：
        process_code: 付款申请模板 processCode；留空时按 template_keyword 自动查找。
        template_keyword: 自动查找模板时的名称关键词，默认“付款申请”。
        user_id: 查询可见模板的钉钉 userId，默认当前测试账号。
        include_raw: 是否在每个控件中附带钉钉原始字段 raw。

    返回：
        success、processCode、formName、controls、paymentSuite、
        fillableFields（可填写字段及参数名）、requiredFields、
        recipientAccountControl 等。
    """
    return get_payment_request_form(
        process_code=process_code,
        template_keyword=template_keyword,
        user_id=user_id,
        include_raw=include_raw,
    )


@mcp.tool()
def dingtalk_submit_payment_request(
    originator_user_id: str,
    dept_id: int = DEFAULT_DEPT_ID,
    process_code: str = "",
    template_keyword: str = DEFAULT_TEMPLATE_KEYWORD,
    company: str = "",
    reason: str = "",
    payment_money: str | float | int = "",
    recipient_name: str = "",
    recipient_account: str | dict | None = None,
    expected_payment_date: str = "",
    hope_payment_date: str = "",
    payment_method: str = "",
    payment_type: str = "",
    principal_user_ids: list[str] | None = None,
    project: str = "",
    customer: str = "",
    supplier: str = "",
    suite_remark: str = "",
    remark: str = "",
    attachment_values: list[dict] | None = None,
    suite_attachment_values: list[dict] | None = None,
    approver_user_ids: list[str] | None = None,
    target_select_actioners: list[dict] | None = None,
    actioner_field: str = "actionerUserIds",
    skip_target_select: bool = False,
    include_empty_controls: bool = True,
    extra_form_values: dict | None = None,
    confirmed: bool = False,
) -> dict:
    r"""提交钉钉“付款申请”审批（dingtalk.businessFinance.payment 套件）。

    参数：
        originator_user_id: 发起人钉钉 userId。
        dept_id: 发起人部门 ID，默认 1。
        process_code: 模板 processCode；留空时按 template_keyword 自动查找。
        template_keyword: 自动查找模板时的名称关键词，默认“付款申请”。
        company: 所属公司，必须命中模板下拉选项。
        reason: 付款事由（必填）。
        payment_money: 付款总额（必填，付款套件子控件 paymentMoney）。
        recipient_name: 收款人全称（必填）。
        recipient_account: 收款账号（必填，RecipientAccountField）。
            可传 JSON 对象或 JSON 字符串，常见字段：
                {"identityType": "ALIPAY_ACCOUNT", "name": "...", "logonId": "..."}
                {"identityType": "BANKCARD", "name": "...", "cardNo": "..."}
            也可传纯文本原样提交。
        expected_payment_date: 预计付款日期（套件子控件 occurDate），yyyy-MM-dd。
        hope_payment_date: 期望付款日期（顶层日期控件），yyyy-MM-dd。
        payment_method: 付款方式（现金 / 支票 / 转账 / 其他）。
        payment_type: 支出类别（套件 CascadeField），可选。
        principal_user_ids: 归属人 userId 列表（套件 InnerContactField），可选。
        project / customer / supplier: 套件内项目 / 客户 / 供应商，可选。
        suite_remark: 付款套件内“备注”。
        remark: 顶层“备注”。
        attachment_values: 顶层“附件”文件对象列表。
        suite_attachment_values: 套件内“附件”文件对象列表。
        approver_user_ids: 自选审批人 userId 列表；为空且 forecast 返回必选
            自选节点时，返回 stage=need_approver 和 approverCandidates。
        target_select_actioners: 直接指定自选审批人配置，格式
            [{"actionerKey": "...", "actionerUserIds": ["..."]}]。
        actioner_field: 公开 API 用 actionerUserIds（默认）；
            dws 网关用 actionerStaffIds。
        skip_target_select: 为 true 时不提交 targetSelectActioners。
        include_empty_controls: 选填简单控件未填时补空字符串（默认 True）。
        extra_form_values: 额外表单字段，key 可为控件 id / bizAlias / label；
            同名 label（如“备注”“附件”）建议用 id 或 bizAlias 区分。
        confirmed: false 只预检；true 才真正创建审批实例。

    返回：
        success / stage / message；
        stage 取值：need_template / unsupported / need_company /
        need_form_values / need_approver / confirm / submitted / failed。
    """
    return submit_payment_request(
        originator_user_id=originator_user_id,
        dept_id=dept_id,
        process_code=process_code,
        template_keyword=template_keyword,
        company=company,
        reason=reason,
        payment_money=payment_money,
        recipient_name=recipient_name,
        recipient_account=recipient_account,
        expected_payment_date=expected_payment_date,
        hope_payment_date=hope_payment_date,
        payment_method=payment_method,
        payment_type=payment_type,
        principal_user_ids=principal_user_ids,
        project=project,
        customer=customer,
        supplier=supplier,
        suite_remark=suite_remark,
        remark=remark,
        attachment_values=attachment_values,
        suite_attachment_values=suite_attachment_values,
        approver_user_ids=approver_user_ids,
        target_select_actioners=target_select_actioners,
        actioner_field=actioner_field,
        skip_target_select=skip_target_select,
        include_empty_controls=include_empty_controls,
        extra_form_values=extra_form_values,
        confirmed=confirmed,
    )


@mcp.tool()
def dingtalk_scan_payment_request_approvers(
    root_dept_id: int = DEFAULT_DEPT_ID,
    limit: int = 200,
    keyword: str = "",
) -> dict[str, Any]:
    """扫描企业部门/成员，返回付款申请可选审批人候选。

    参数：
        root_dept_id: 从哪个部门开始扫描，默认根部门 1。
        limit: 最多返回多少个候选人，默认 200。
        keyword: 可选过滤词，按姓名 / 部门名 / userId 模糊匹配。

    返回：
        success、count、approvers[{userId,name,deptName,admin,leader}]。
    """
    return scan_payment_request_approvers(
        root_dept_id=root_dept_id,
        limit=limit,
        keyword=keyword,
    )


# ============================================================
# 命令行交互模式
# ============================================================

def _display_default_text(default: Any) -> str:
    if isinstance(default, (dict, list)):
        return _json_compact(default)
    return str(default)


def prompt_recipient_account_steps(required: bool) -> Any:
    while True:
        print("分步填写收款账户信息（不确定的字段直接回车留空）：")
        identity_type = input("  identityType（如 ALIPAY_ACCOUNT / BANKCARD）：").strip()
        name = input("  账户名称 name：").strip()
        card_no = input("  银行卡号 cardNo：").strip()
        logon_id = input("  支付宝账号 logonId：").strip()

        account: dict[str, Any] = {}

        if identity_type:
            account["identityType"] = identity_type
        if name:
            account["name"] = name
        if card_no:
            account["cardNo"] = card_no
        if logon_id:
            account["logonId"] = logon_id

        if account:
            return account

        if not required:
            return None

        print("该项必填，请填写收款账户信息。")


def prompt_recipient_account(
    label: str,
    required: bool,
    default: Any = _MISSING,
) -> Any:
    print(f"\n【{label}】（RecipientAccountField，{'必填' if required else '选填'}）")
    print("  可直接输入 JSON（字段：identityType / name / cardNo / logonId），")
    print("  输入 s 回车进入分步填写。")

    has_default = default is not _MISSING and default not in (None, "")

    if has_default:
        print(f"  默认值（直接回车使用）：{_display_default_text(default)}")
        prompt_hint = "回车用默认 / 直接输入 JSON 或文本 / s 分步填写"
    else:
        prompt_hint = "JSON 或直接回车分步填写"

    while True:
        raw = input(f"收款账号（{prompt_hint}）：").strip()

        if not raw:
            if has_default:
                return copy.deepcopy(default)
            return prompt_recipient_account_steps(required)

        if raw.lower() == "s":
            return prompt_recipient_account_steps(required)

        if raw[0] in "{[":
            try:
                return json.loads(raw)
            except json.JSONDecodeError:
                print("JSON 解析失败，已按纯文本处理。")
                return raw

        return raw


def prompt_field_value(field: dict[str, Any], default: Any = _MISSING) -> Any:
    label = str(field.get("label") or "")
    component = str(field.get("componentName") or "")
    required = bool(field.get("required"))
    options = [str(option) for option in (field.get("options") or []) if str(option).strip()]
    fmt = str(field.get("format") or "")
    has_default = default is not _MISSING and default not in (None, "")
    default_text = _display_default_text(default) if has_default else ""

    if component == "RecipientAccountField":
        return prompt_recipient_account(label, required, default)

    if component == "DDSelectField":
        if options:
            print(f"\n【{label}】{'必填' if required else '选填'}，可选值：")

            for index, option in enumerate(options, 1):
                print(f"  {index}. {option}")

            hint = f"回车用默认（{default_text}）" if has_default else "回车跳过"

            while True:
                raw = input(f"请选择（序号或选项值，{hint}）：").strip()

                if not raw:
                    if has_default:
                        return copy.deepcopy(default)
                    if required:
                        print("该项必填，请选择。")
                        continue
                    return None

                if raw.isdigit() and 1 <= int(raw) <= len(options):
                    return options[int(raw) - 1]

                if raw in options:
                    return raw

                print("不在可选范围内，请重新输入。")

        hint = f"，默认 {default_text}" if has_default else ""

        while True:
            raw = input(f"\n【{label}】{'必填' if required else '选填'}{hint}：").strip()

            if not raw:
                if has_default:
                    return copy.deepcopy(default)
                if not required:
                    return None
                print("该项必填，请填写。")
                continue

            return raw

    if component == "InnerContactField":
        default_ids = normalize_id_list(default) if has_default else []
        hint = (
            f"（userId，多个用逗号分隔，默认 {','.join(default_ids)}）"
            if default_ids
            else "（userId，多个用逗号分隔）"
        )

        while True:
            raw = input(f"\n【{label}】{'必填' if required else '选填'}{hint}：").strip()

            if not raw:
                if default_ids:
                    return list(default_ids)
                if required:
                    print("该项必填，请填写。")
                    continue
                return None

            user_ids = normalize_id_list(raw)

            if user_ids:
                return user_ids

    if component == "MoneyField":
        hint = f"（金额数字，默认 {default_text}）" if has_default else "（金额数字）"

        while True:
            raw = input(f"\n【{label}】{'必填' if required else '选填'}{hint}：").strip()

            if not raw:
                if has_default:
                    return str(default)
                if required:
                    print("该项必填，请填写。")
                    continue
                return None

            try:
                normalize_money(raw)
            except ValueError as exc:
                print(str(exc))
                continue

            return raw

    if component == "DDDateField":
        fmt_hint = fmt or "yyyy-MM-dd"
        hint = (
            f"（格式 {fmt_hint}，默认 {default_text}）"
            if has_default
            else f"（格式 {fmt_hint}）"
        )

        while True:
            raw = input(f"\n【{label}】{'必填' if required else '选填'}{hint}：").strip()

            if not raw:
                if has_default:
                    return default
                if not required:
                    return None
                print("该项必填，请填写。")
                continue

            return raw

    if component == "DDDateRangeField":
        fmt_hint = fmt or "yyyy-MM-dd"

        while True:
            raw = input(
                f"\n【{label}】{'必填' if required else '选填'}"
                f"（两个时间，逗号分隔，格式 {fmt_hint}）："
            ).strip()

            if not raw:
                if required:
                    print("该项必填，请填写。")
                    continue
                return None

            parts = [
                part.strip()
                for part in raw.replace("，", ",").split(",")
                if part.strip()
            ]

            if len(parts) == 2:
                return parts

            print("需要两个时间值，用逗号分隔。")

    hint = f"，默认 {default_text}" if has_default else ""

    while True:
        raw = input(f"\n【{label}】{'必填' if required else '选填'}{hint}：").strip()

        if not raw:
            if has_default:
                return copy.deepcopy(default)
            if not required:
                return None
            print("该项必填，请填写。")
            continue

        return raw


def _resolve_approvers_interactive(
    result: dict,
    submit_params: dict,
    args: argparse.Namespace,
) -> tuple[dict | None, dict]:
    candidates = result.get("approverCandidates") or []

    if not candidates:
        scanned = scan_payment_request_approvers(
            root_dept_id=args.dept_id,
            limit=200,
        )
        candidates = scanned.get("approvers") or []

    if not candidates:
        print("需要自选审批人，但没有扫描到候选人。")
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return None, submit_params

    print("\n该表单需要自选审批人，请选择（可多选，逗号分隔）：")

    for index, item in enumerate(candidates, 1):
        tags = []

        if item.get("admin"):
            tags.append("管理员")
        if item.get("leader"):
            tags.append("主管")

        tag = f" [{'/'.join(tags)}]" if tags else ""
        print(
            f"  {index:>3}. {item.get('name') or '(未知姓名)'} | "
            f"{item.get('deptName') or '-'} | "
            f"userId={item.get('userId')}{tag}"
        )

    try:
        raw = input("请输入审批人编号（逗号分隔，回车跳过）：").strip()
    except (EOFError, KeyboardInterrupt):
        print("\n已取消。")
        return None, submit_params

    selected: list[str] = []

    for part in re.split(r"[,，\s]+", raw):
        if not part:
            continue

        if part.isdigit():
            index = int(part)

            if 1 <= index <= len(candidates):
                user_id = str(candidates[index - 1].get("userId") or "")

                if user_id and user_id not in selected:
                    selected.append(user_id)
            else:
                print(f"忽略无效编号：{part}")
        elif part not in selected:
            # 也允许直接输入 userId
            selected.append(part)

    if not selected:
        print("未选择审批人，已停止。")
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return None, submit_params

    submit_params["approver_user_ids"] = selected
    print("已选择审批人，重新预检...")
    return submit_payment_request(**submit_params), submit_params


def build_default_submit_values() -> dict[str, Any]:
    values: dict[str, Any] = {}

    for role, default in TEST_DEFAULT_BY_ROLE.items():
        param = ROLE_PARAMS.get(role)

        if param:
            values[param] = copy.deepcopy(default)

    return values


def _is_recipient_account_error(result: dict) -> bool:
    error = result.get("createError") or {}
    code = str(error.get("code") or "")
    message = str(error.get("message") or "")

    if code != "formConverterError":
        return False

    return "收款账号" in message or "收款账户" in message


def _print_submitted_summary(result: dict) -> None:
    print(f"\n提交成功，instanceId={result.get('instanceId')}")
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
        print("暂未查到审批任务；如有自选节点请到钉钉客户端处理。")


def parse_cli_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "钉钉“付款申请”MCP 工具。"
            "不带参数是终端交互；--yes 使用硬编码测试数据直接提交；"
            "--precheck-only 只预检；--serve 启动 MCP Server。"
        )
    )

    parser.add_argument("--serve", action="store_true", help="启动 MCP stdio Server")
    parser.add_argument("--process-code", default="", help="付款申请模板 processCode")
    parser.add_argument("--template-keyword", default=DEFAULT_TEMPLATE_KEYWORD)
    parser.add_argument("--user-id", default=DEFAULT_USER_ID)
    parser.add_argument("--dept-id", type=int, default=DEFAULT_DEPT_ID)
    parser.add_argument("--precheck-only", action="store_true", help="只预检，不提交")
    parser.add_argument(
        "--yes",
        action="store_true",
        help="使用硬编码测试数据（TEST_DEFAULT_VALUES）直接提交，不再终端交互",
    )
    parser.add_argument(
        "--no-account-variants",
        action="store_true",
        help="--yes 模式下收款账号报错时不自动尝试候选格式",
    )
    parser.add_argument(
        "--no-empty-controls",
        action="store_true",
        help="选填简单控件未填时不补空字符串",
    )

    return parser.parse_args(argv)


def run_interactive_cli(args: argparse.Namespace) -> int:
    print("=" * 72)
    print("钉钉付款申请：扫描表单 -> 预检 -> 提交")
    print("=" * 72)

    form = get_payment_request_form(
        process_code=args.process_code,
        template_keyword=args.template_keyword,
        user_id=args.user_id,
        include_raw=False,
    )

    if not form.get("success"):
        print(json.dumps(form, ensure_ascii=False, indent=2))
        return 0

    process_code = form["processCode"]
    print(f"模板：{form.get('formName')}（processCode={process_code}）")

    if form.get("templateUrl"):
        print(f"客户端地址：{form['templateUrl']}")

    fields = form.get("fillableFields") or []
    print("\n表单字段：")

    for index, item in enumerate(fields, 1):
        required = "必填" if item.get("required") else "选填"
        options = item.get("options") or []
        opt_text = ("  可选：" + " / ".join(options)) if options else ""
        in_suite = " [付款套件]" if item.get("inSuite") else ""
        print(
            f"  {index:>2}. {item.get('label')} | "
            f"{item.get('componentName')} | {required}{in_suite}{opt_text}"
        )

    values: dict[str, Any] = {}
    skipped_notes: list[str] = []

    if args.yes:
        print("\n[硬编码测试模式] 使用以下测试数据（无需终端输入）：")
        print(json.dumps(TEST_DEFAULT_VALUES, ensure_ascii=False, indent=2))
        values = build_default_submit_values()

        for item in fields:
            if not item.get("param") or not item.get("promptable", True):
                skipped_notes.append(
                    f"{item.get('label')}（{item.get('componentName')}）"
                )
    else:
        print("\n开始填写（必填项直接回车使用默认测试值，选填项直接回车跳过）：")

        try:
            for item in fields:
                param = item.get("param")

                if not param or not item.get("promptable", True):
                    skipped_notes.append(
                        f"{item.get('label')}（{item.get('componentName')}）"
                    )
                    continue

                default = TEST_DEFAULT_BY_ROLE.get(item.get("role"), _MISSING)
                value = prompt_field_value(item, default=default)

                if not _is_empty(value):
                    values[param] = value
        except (EOFError, KeyboardInterrupt):
            print("\n已取消输入。")
            return 0

    if skipped_notes:
        print("\n以下复杂/可选控件未在终端采集，可用 MCP 参数 extra_form_values 等提供：")
        for note in skipped_notes:
            print("  -", note)

    submit_params: dict[str, Any] = {
        "originator_user_id": args.user_id,
        "dept_id": args.dept_id,
        "process_code": process_code,
        "include_empty_controls": not args.no_empty_controls,
        "confirmed": False,
        **values,
    }

    print("\n正在进行预检（confirmed=False）...")
    result = submit_payment_request(**submit_params)

    while result.get("stage") == "need_approver":
        result, submit_params = _resolve_approvers_interactive(
            result,
            submit_params,
            args,
        )

        if result is None:
            return 0

    if result.get("stage") != "confirm":
        print(json.dumps(result, ensure_ascii=False, indent=2))

        if result.get("message"):
            print(f"\n{result.get('message')}")

        return 0

    print("\n预检通过，即将提交的表单内容：")
    print(
        json.dumps(
            {
                "processCode": result.get("processCode"),
                "formName": result.get("formName"),
                "company": result.get("company"),
                "reason": result.get("reason"),
                "paymentMoney": result.get("paymentMoney"),
                "recipientName": result.get("recipientName"),
                "recipientAccount": result.get("recipientAccount"),
                "formComponentValues": result.get("formComponentValues"),
                "targetSelectActioners": result.get("targetSelectActioners"),
                "warnings": result.get("warnings"),
            },
            ensure_ascii=False,
            indent=2,
        )
    )

    if args.precheck_only:
        print("\n已指定 --precheck-only，未真实提交。")
        return 0

    if not args.yes:
        try:
            answer = input("\n确认提交？输入 y 继续，其他退出：").strip().lower()
        except (EOFError, KeyboardInterrupt):
            print("\n已取消。")
            return 0

        if answer != "y":
            print("已取消。")
            return 0

    # --yes 硬编码测试模式：逐个尝试收款账号候选格式；
    # 失败（formConverterError 失败控件=收款账号）不会创建审批单，成功即停止。
    if args.yes:
        variants: list[dict[str, Any]] = [
            {
                "label": "默认测试值（TEST_DEFAULT_VALUES.recipient_account）",
                "value": copy.deepcopy(TEST_DEFAULT_VALUES["recipient_account"]),
            }
        ]

        if not args.no_account_variants:
            for variant in RECIPIENT_ACCOUNT_TEST_VARIANTS:
                if variant["value"] == TEST_DEFAULT_VALUES["recipient_account"]:
                    continue
                variants.append(variant)
    else:
        variants = [
            {
                "label": "当前填写值",
                "value": copy.deepcopy(submit_params.get("recipient_account")),
            }
        ]

    last_result: dict[str, Any] = result

    for index, variant in enumerate(variants, 1):
        print("\n" + "-" * 72)
        print(f"提交尝试 {index}/{len(variants)}：{variant['label']}")
        print("-" * 72)

        params = dict(submit_params)
        params["recipient_account"] = copy.deepcopy(variant["value"])
        params["confirmed"] = True
        attempt = submit_payment_request(**params)
        last_result = attempt

        if attempt.get("stage") == "submitted":
            print(json.dumps(attempt, ensure_ascii=False, indent=2))
            _print_submitted_summary(attempt)
            return 0

        error = attempt.get("createError") or {}
        print(
            f"  失败：HTTP {error.get('httpStatus')} | "
            f"code={error.get('code') or ''} | "
            f"message={error.get('message') or attempt.get('message') or ''}"
        )

        if not _is_recipient_account_error(attempt):
            print(json.dumps(attempt, ensure_ascii=False, indent=2))
            return 0

        if index < len(variants):
            print("  失败控件是“收款账号”，继续尝试下一个候选格式...")

    print("\n" + "=" * 72)

    if len(variants) == 1:
        print("提交失败，审批单未创建。最后返回：")
    else:
        print("所有收款账号候选格式都提交失败，审批单未创建。最后返回：")

    print(json.dumps(last_result, ensure_ascii=False, indent=2))

    if _is_recipient_account_error(last_result):
        print(
            "\n说明：失败控件是“收款账号”（RecipientAccountField）。"
            "该控件公开文档没有稳定提交格式，可能不支持通过公开“发起审批实例”接口提交。"
            "可继续在钉钉客户端手工提交，或把模板中收款账号控件换成普通文本控件。"
        )

    return 0


def main(argv: list[str] | None = None) -> int:
    configure_console_utf8()
    args = parse_cli_args(argv if argv is not None else sys.argv[1:])

    if args.serve:
        mcp.run(transport="stdio")
        return 0

    return run_interactive_cli(args)


if __name__ == "__main__":
    raise SystemExit(main())
