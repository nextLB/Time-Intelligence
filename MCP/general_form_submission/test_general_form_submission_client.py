"""钉钉通用表单测试客户端。

主流程分三步：
    ① 查询审批表单：按名称找到表单，拿到 processCode 和 schema。
    ② 获取用户输入参数：根据 schema 的必填字段，在终端提示输入；
       图片控件支持公网 URL 或本地图片路径（本地图片会先上传换 media_id）。
    ③ 自动提交表单：先调用通用提交工具；如果流程预测返回需要审批人/抄送人，
       提示输入 userId，补齐 target_select_actioners 后重新提交。

运行：
    python test_general_form_submission_client.py
"""

import asyncio
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

import httpx
from langchain_mcp_adapters.client import MultiServerMCPClient


# ==================== 一、配置区 ====================

DINGTALK_CLIENT_ID = "dingwhe0uqdkqbozi33g"
DINGTALK_CLIENT_SECRET = "Jb62fhFXPku0BHzj7e6s_U5oN7dSQfqcPULtq8i-2awi5NVzedjlZVSDB4U_yq6O"

"""
  ====================================================================================================
  钉钉通用表单提交能力清单
  ====================================================================================================
  总计：76 个可见审批模板
    A. 可以直接自动提交：27 个（含 MCP联调测试一）
    B. 可以提交，但需要手动补必填值：18 个
    C. 不能通过通用工具提交：31 个
    D. schema 获取失败：0 个

  ====================================================================================================
  A. 可以直接自动提交（27 个）
  ====================================================================================================
  序号  表单名称                      备注
  ----------------------------------------------------------------------------------------------------
  1     工作总结
  2     招聘需求
  3     绩效自评
  4     用车申请
  5     物品领用
  6     通用审批
  7     采购
  8     名片印制申请
  9     紧急问题速报
  10    体验极速审批-申请单示例
  11    业绩日报
  12    办公场所消毒通风
  13    防疫物资申领
  14    状态异常人员报备单
  15    物品入库单
  16    报销申请
  17    易招聘-招聘需求
  18    易招聘-录用审批
  19    发薪审批
  20    日常报销                      会跳过可选 DDBizSuite，需实测
  21    差旅报销                      会跳过可选 DDBizSuite，需实测
  22    通知供应商发货单
  23    采购单
  24    客户工单
  25    客户收货确认单
  26    访客登记
  27    MCP联调测试一                 已验证可提交

  ====================================================================================================
  B. 可以提交，但需要手动补必填值（18 个）
  ====================================================================================================
  序号  表单名称              需要补的字段
  ----------------------------------------------------------------------------------------------------
  1     项目立项申请          项目负责人、部门配备需求、["期望启动时间","计划结束时间"]、立项申请书附件
  2     设备巡检              设备图片
  3     售后工单              故障图片
  4     进出办公场所申请      ["预计进入时间","预计离开时间"]
  5     复工申请单            ["当前时间","当前地点"]
  6     健康承诺书            部门、["当前时间","当前地点"]
  7     问题反馈              客户
  8     发起订购              客户、订购金额
  9     物品领用申请          物品品类、物品名称、单位
  10    来料检验单            送检员、检验员
  11    来料不良处理单        检验单号
  12    项目总结              项目负责人、项目组成员
  13    项目节点进度汇报      项目负责人、项目组成员、进度表、图纸、代码等源文件附件
  14    薪酬调整申请          所属部门
  15    调薪审批              调薪员工
  16    定薪审批              定薪员工
  17    供应商合同            附件
  18    客户合同              附件

  ====================================================================================================
  C. 不能通过通用工具提交（31 个）
  ====================================================================================================
  序号  表单名称              原因 / 套件类型
  ----------------------------------------------------------------------------------------------------
  1     请假                  DDHolidayField        (over)
  2     补卡申请              attendance.supply     (Let's not worry about it for now, since the form styles are inconsistent.)
  3     加班                  attendance.batchovertime  (Let's not worry about it for now, since the form styles are inconsistent.)
  4     报销                  RecipientAccountField     (Let's not worry about it for now, since the form styles are inconsistent.)
  5     备用金申请            InvoiceField、RecipientAccountField   (Let's not worry about it for now, since the form styles are inconsistent.)
  6     付款申请              RecipientAccountField、dingtalk.businessFinance.payment   (over)
  7     出差                  alitrip.business
  8     外出                  attendance.goout      (over)
  9     调岗申请              hrm.transfer
  10    离职交接              hrm.handOver
  11    入职审批              hrm.hire
  12    转正                  hrm.regular
  13    离职申请              hrm.termination
  14    拜访记录              attendance.goout
  15    合同审批申请          open.com.dd.suite.icontract
  16    用章申请              open.com.dd.suite.seal
  17    子管理员权限申请      official.permissionApply
  18    商旅报销              alitrip.reimbursement
  19    付款单                dingtalk.businessFinance.payment
  20    收款单                dingtalk.businessFinance.collection
  21    备用金                dingtalk.businessFinance.reserve
  22    备用金核销            dingtalk.businessFinance.reserveVerification
  23    备用金还款            dingtalk.businessFinance.reserveReturned
  24    应收单                dingtalk.businessFinance.receivable
  25    应收坏账              dingtalk.businessFinance.badDebt
  26    应收回款              dingtalk.businessFinance.returned
  27    应付单                dingtalk.businessFinance.payable
  28    应付实付              dingtalk.businessFinance.payablePayment
  29    应付免付              dingtalk.businessFinance.noPayment
  30    转账申请              dingtalk.businessFinance.transfer
  31    修改个人档案          dingtalk.hrm.integratedSuite

  ---

"""
# 要测试的表单名称；可选示例：
# 补卡申请 / 加班 / 用章申请 / MCP联调测试一 / 进出办公场所申请
# TARGET_FORM_NAME = "进出办公场所申请"
# TARGET_FORM_NAME = "工作总结"
# TARGET_FORM_NAME = "招聘需求"
# TARGET_FORM_NAME = "绩效自评"
# ......
# TARGET_FORM_NAME = "设备巡检"
# ......
TARGET_FORM_NAME = "供应商合同"


# 名称匹配方式：False = 优先精确、其次包含匹配；True = 仅精确匹配
EXACT_MATCH = False

# 查询范围：留空表示企业全部表单；填写 userId 则只看该员工可见表单
TARGET_USER_ID = ""

# 查找时每页数量，范围 1-100
MAX_RESULTS = 100

# 发起人信息
ORIGINATOR_USER_ID = "025861424151672834"
ORIGINATOR_DEPT_ID = 1

# 预先写死的控件值，格式 {控件label: 值}。
# 交互模式只提示“必填且这里没有值”的字段；选填字段不会自动填。
# 例如「进出办公场所申请」：
# FORM_VALUES = {
#     '["预计进入时间","预计离开时间"]': ["2026-12-10 09:00", "2026-12-10 18:00"],
#     "当前体温": "36.5",
# }
FORM_VALUES: dict[str, Any] = {}

# 非交互模式下，缺失值是否自动填充测试值
AUTO_FILL_MISSING = True

# 是否在终端里交互式补齐必填字段
MANUAL_INPUT = True

# 交互模式下，提交前是否再确认一次
CONFIRM_BEFORE_SUBMIT = True

# 是否允许真实提交
# False：以 confirmed=False 调用，只预检，不创建实例。
# True：会真实创建审批实例，请确认表单和值无误后再用。
SUBMIT_CONFIRMED = True

MCP_SERVER_PATH = str(
    Path(__file__).resolve().with_name("general_form_submission_mcp.py")
)


# ==================== 二、MCP 结果处理 ====================

def configure_console_utf8() -> None:
    """Windows 控制台统一用 UTF-8，避免中文乱码。"""
    if sys.platform != "win32":
        return

    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(encoding="utf-8")
        except Exception:
            pass


def parse_tool_result(result: Any) -> dict[str, Any]:
    """把 MCP 工具返回的 content/JSON 统一解析成 dict。"""
    if hasattr(result, "content"):
        result = result.content

    if isinstance(result, dict):
        return result

    if isinstance(result, str):
        text = result.strip()
    elif isinstance(result, list):
        texts: list[str] = []
        for block in result:
            if isinstance(block, dict) and block.get("text"):
                texts.append(str(block["text"]))
            elif hasattr(block, "text") and block.text:
                texts.append(str(block.text))
        text = "\n".join(texts).strip()
    else:
        return {
            "success": False,
            "error": f"无法识别的 MCP 返回类型：{type(result)}",
            "rawResult": str(result),
        }

    if not text:
        return {"success": False, "error": "MCP 工具返回了空内容"}

    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return {"success": False, "error": text}

    if not isinstance(data, dict):
        return {
            "success": False,
            "error": "MCP 工具返回的 JSON 不是对象",
            "rawResult": data,
        }

    return data


def find_tool(tools: list[Any], name: str) -> Any:
    """按名称从 MCP 工具列表中找到工具对象。"""
    for tool in tools:
        if tool.name == name:
            return tool

    raise RuntimeError(
        f"未找到工具：{name}\n"
        f"当前工具：{[tool.name for tool in tools]}"
    )


def show(title: str, data: Any) -> None:
    """打印一个带标题的 JSON/对象，超长时截断。"""
    print("-" * 88)
    print(title)
    print("-" * 88)
    if isinstance(data, (dict, list)):
        text = json.dumps(data, ensure_ascii=False, indent=2, default=str)
    else:
        text = str(data)
    if len(text) > 4000:
        text = text[:4000] + f"\n...（已截断，原长度 {len(text)}）"
    print(text)
    print()


def print_control_summary(schema: dict[str, Any]) -> None:
    """打印 schema 里的控件列表，包含套件子控件。"""
    controls = schema.get("controls") or []
    print(f"  控件数量：{schema.get('controlCount') or len(controls)}")

    for control in controls:
        component = control.get("componentName") or ""
        label = control.get("label") or "（无label）"
        required = "必填" if control.get("required") else "选填"
        biz_type = control.get("bizType") or ""
        options = control.get("options") or []

        extra_parts: list[str] = []
        if biz_type:
            extra_parts.append(f"bizType：{biz_type}")
        if options:
            extra_parts.append(f"选项：{' / '.join(str(o) for o in options)}")
        extra = ("  " + "；".join(extra_parts)) if extra_parts else ""

        print(f"    - [{component}] {label}（{required}）{extra}")

        for child in control.get("children") or []:
            child_component = child.get("componentName") or ""
            child_label = child.get("label") or "（无label）"
            child_required = "必填" if child.get("required") else "选填"
            child_biz_type = child.get("bizType") or ""
            child_extra = (
                f"  bizType：{child_biz_type}" if child_biz_type else ""
            )
            print(
                f"        - [{child_component}] {child_label}"
                f"（{child_required}）{child_extra}"
            )


# ==================== 三、终端输入（第二步用） ====================

class UnsupportedControlError(RuntimeError):
    """当前交互输入不支持的控件类型。"""


def display_control_label(control: dict[str, Any]) -> str:
    """把 DDDateRangeField 的 JSON 数组 label 显示得更友好。"""
    label = str(control.get("label") or "").strip()
    component = control.get("componentName") or ""

    if label.startswith("[") and label.endswith("]"):
        try:
            parts = json.loads(label)
        except json.JSONDecodeError:
            parts = None
        if isinstance(parts, list):
            text = " / ".join(str(part) for part in parts if part)
            if text:
                return text

    return label or component


# ---------- 图片上传（DDPhotoField 本地文件） ----------

_access_token: str | None = None
_access_token_expires_at = 0.0

IMAGE_CONTENT_TYPES = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".gif": "image/gif",
    ".bmp": "image/bmp",
}


def get_access_token() -> str:
    """获取并缓存钉钉企业内部应用 accessToken（测试客户端直连上传用）。"""
    global _access_token
    global _access_token_expires_at

    now = time.monotonic()
    if _access_token and now < _access_token_expires_at:
        return _access_token

    with httpx.Client(timeout=30) as client:
        response = client.post(
            "https://api.dingtalk.com/v1.0/oauth2/accessToken",
            json={
                "appKey": DINGTALK_CLIENT_ID,
                "appSecret": DINGTALK_CLIENT_SECRET,
            },
        )

    if response.status_code != 200:
        raise RuntimeError(
            f"获取 accessToken 失败：HTTP {response.status_code}, "
            f"{response.text[:500]}"
        )

    data = response.json()
    token = data.get("accessToken")
    if not token:
        raise RuntimeError(f"钉钉未返回 accessToken：{data}")

    expire_in = int(data.get("expireIn", 7200))
    _access_token = token
    _access_token_expires_at = time.monotonic() + max(expire_in - 300, 60)
    return token


def upload_local_image(file_path: str) -> str:
    """上传本地图片，返回 DDPhotoField 可用的 media_id。

    说明：
        - 使用钉钉 media/upload 接口；
        - 仅支持 jpg/jpeg/png/gif/bmp，最大 20MB；
        - 返回值已在流程预测接口中验证过可被 DDPhotoField 接受。
    """
    path = Path(file_path).expanduser()

    if not path.is_file():
        raise ValueError(f"文件不存在：{path}")

    suffix = path.suffix.lower()
    content_type = IMAGE_CONTENT_TYPES.get(suffix)
    if not content_type:
        raise ValueError(
            "仅支持 jpg/jpeg/png/gif/bmp 图片：" + path.name
        )

    if path.stat().st_size > 20 * 1024 * 1024:
        raise ValueError(f"图片不能超过 20MB：{path}")

    access_token = get_access_token()

    with httpx.Client(timeout=60) as client:
        response = client.post(
            "https://oapi.dingtalk.com/media/upload",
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

    print(f"  已上传图片：{path.name} -> {media_id}")
    return str(media_id)


def resolve_photo_values(raw: str) -> list[str]:
    """把 DDPhotoField 输入解析成 URL/media_id 列表。

    每一项可以是：
        - http:// 或 https:// 开头的公网图片 URL
        - 本地图片路径（会上传并转成 media_id）
    """
    items = [
        part.strip().strip('"').strip("'")
        for part in raw.replace("，", ",").split(",")
        if part.strip()
    ]
    if not items:
        raise ValueError("至少输入一个图片 URL 或本地路径")

    values: list[str] = []

    for item in items:
        if item.startswith(("http://", "https://")):
            values.append(item)
            continue

        if Path(item).expanduser().is_file():
            values.append(upload_local_image(item))
            continue

        raise ValueError(
            f"不是 http(s) URL，也不是存在的本地文件：{item}"
        )

    return values


def prompt_required_value(control: dict[str, Any]) -> Any:
    """按控件类型在终端提示输入一个必填值。"""
    component = control.get("componentName") or ""
    label = display_control_label(control)
    options = [str(option) for option in control.get("options") or []]

    # 文本类
    if component in (
        "TextField",
        "TextareaField",
        "PhoneField",
    ):
        value = input(f"  {label}：").strip()
        if not value:
            raise ValueError("不能为空")
        return value

    # 数字/金额/评分
    if component in ("NumberField", "MoneyField", "StarRatingField"):
        value = input(f"  {label}（数字）：").strip()
        if not value:
            raise ValueError("不能为空")
        try:
            float(value)
        except ValueError as exc:
            raise ValueError("请输入数字") from exc
        return value

    # 日期
    if component == "DDDateField":
        fmt = control.get("format") or "yyyy-MM-dd 或 yyyy-MM-dd HH:mm"
        value = input(f"  {label}（格式 {fmt}）：").strip()
        if not value:
            raise ValueError("不能为空")
        return value

    # 日期区间
    if component == "DDDateRangeField":
        fmt = control.get("format") or "yyyy-MM-dd 或 yyyy-MM-dd HH:mm"
        raw = input(
            f"  {label}（两个时间，逗号分隔，格式 {fmt}）："
        ).strip()
        parts = [
            part.strip()
            for part in raw.replace("，", ",").split(",")
            if part.strip()
        ]
        if len(parts) != 2:
            raise ValueError("时间区间需要两个值，用逗号分隔")
        return parts

    # 单选
    if component == "DDSelectField":
        if options:
            print("  可选值：")
            for index, option in enumerate(options, 1):
                print(f"    {index}. {option}")
            raw = input(f"  请选择 {label}（序号或值）：").strip()
            if raw.isdigit() and 1 <= int(raw) <= len(options):
                return options[int(raw) - 1]
            if raw and raw in options:
                return raw
            raise ValueError("请输入序号或选项值：" + " / ".join(options))

        value = input(
            f"  {label}（该控件没有返回选项，请输入有效值）："
        ).strip()
        if not value:
            raise ValueError("不能为空")
        return value

    # 多选
    if component == "DDMultiSelectField":
        if options:
            print("  可选值：")
            for index, option in enumerate(options, 1):
                print(f"    {index}. {option}")
            raw = input(f"  请选择 {label}（多个用逗号分隔）：").strip()
            selected: list[str] = []
            for part in raw.replace("，", ",").split(","):
                part = part.strip()
                if not part:
                    continue
                if part.isdigit() and 1 <= int(part) <= len(options):
                    selected.append(options[int(part) - 1])
                elif part in options:
                    selected.append(part)
                else:
                    raise ValueError(
                        "值不在选项中：" + " / ".join(options)
                    )
            if not selected:
                raise ValueError("至少选择一个值")
            return selected

        raw = input(f"  {label}（多个用逗号分隔）：").strip()
        values = [
            part.strip()
            for part in raw.replace("，", ",").split(",")
            if part.strip()
        ]
        if not values:
            raise ValueError("至少输入一个值")
        return values

    # 联系人 / 部门：都传 ID 列表
    if component in ("InnerContactField", "DepartmentField"):
        raw = input(f"  {label}（ID，多个用逗号分隔）：").strip()
        values = [
            part.strip()
            for part in raw.replace("，", ",").split(",")
            if part.strip()
        ]
        if not values:
            raise ValueError("至少输入一个 ID")
        return values

    # 图片：传公网 URL 或本地路径（本地路径会先上传换 media_id）
    if component == "DDPhotoField":
        raw = input(
            f"  {label}（图片 URL 或本地文件路径，多个用逗号分隔）："
        ).strip()
        return resolve_photo_values(raw)

    # 附件：需要钉盘 spaceId/fileId，不能只给本地路径
    if component == "DDAttachment":
        raise UnsupportedControlError(
            f"{label} 是 DDAttachment，需要先上传到审批钉盘拿到 "
            "spaceId/fileId；当前交互测试不支持本地路径直传。"
            "请在 FORM_VALUES 里手动提供文件对象，或在钉钉客户端提交。"
        )

    # 当前通用工具还没有稳定格式的特殊控件
    if component in (
        "TimeAndLocationField",
        "CRMCustomerField",
        "CalculateField",
    ):
        raise UnsupportedControlError(
            f"{label} 是 {component}，当前通用工具还没有稳定的输入格式；"
            "请先在 FORM_VALUES 里手动提供正确格式，或在钉钉客户端提交。"
        )

    raise UnsupportedControlError(
        f"{label} 的控件类型 {component or '未知'} 当前交互测试不支持；"
        "请在 FORM_VALUES 里手动提供。"
    )


def collect_manual_values(
    schema: dict[str, Any],
    initial: dict[str, Any],
) -> dict[str, Any]:
    """交互式补齐 schema 中所有必填但没有值的字段。"""
    values = dict(initial)

    for control in schema.get("controls") or []:
        if not control.get("required"):
            continue

        component = control.get("componentName") or ""

        if component == "TextNote":
            continue

        key = str(control.get("label") or "").strip() or component

        if key in values and values[key] not in (None, "", [], {}):
            continue

        label = display_control_label(control)
        print(f"\n必填字段：{label}（{component}）")

        while True:
            try:
                values[key] = prompt_required_value(control)
                break
            except ValueError as exc:
                print(f"  输入有误：{exc}")

    return values


def prompt_target_select_actioners(
    nodes: list[dict[str, Any]],
) -> list[dict[str, Any]] | None:
    """为必选自选审批人/抄送人节点提示输入 userId。

    返回：
        成功：[{"actionerKey": "...", "actionerUserIds": [...]}]
        取消/未输入：None
    """
    print("\n该表单需要选择审批人/抄送人：")
    actioners: list[dict[str, Any]] = []

    for node in nodes:
        activity_name = (
            node.get("activityName")
            or node.get("activityId")
            or "审批节点"
        )
        actor_type = node.get("actorType") or "approver"
        actor_key = str(node.get("actorKey") or "").strip()

        if not actor_key:
            print(f"  节点 {activity_name} 缺少 actorKey，无法提交。")
            return None

        role = (
            "审批人"
            if actor_type == "approver"
            else "抄送人"
            if actor_type == "notifier"
            else actor_type
        )

        if activity_name == role:
            prompt_label = role
        else:
            prompt_label = f"{activity_name}（{role}）"

        raw = input(
            f"  {prompt_label} userId，多个用逗号分隔："
        ).strip()
        user_ids = [
            part.strip()
            for part in raw.replace("，", ",").split(",")
            if part.strip()
        ]

        if not user_ids:
            print("  至少输入一个 userId。")
            return None

        actioners.append(
            {
                "actionerKey": actor_key,
                "actionerUserIds": user_ids,
            }
        )

    return actioners


# ==================== 四、主流程三步 ====================

async def step1_find_form(
    find_tool_obj: Any,
) -> tuple[dict[str, Any], dict[str, Any]] | None:
    """第一步：按名称查询审批表单。

    返回：
        成功：(form, schema)
        失败：None
    """
    print("\n" + "=" * 88)
    print(f"① 查询审批表单：{TARGET_FORM_NAME}")
    print("=" * 88)

    find_result = parse_tool_result(
        await find_tool_obj.ainvoke(
            {
                "form_name": TARGET_FORM_NAME,
                "exact_match": EXACT_MATCH,
                "user_id": TARGET_USER_ID,
                "max_results": MAX_RESULTS,
                "include_raw": False,
            }
        )
    )

    if not find_result.get("found"):
        print(f"未找到表单：{find_result.get('message') or find_result}")
        names = find_result.get("availableNames") or []
        if names:
            print("\n企业内可用表单名称：")
            for name in names:
                print(f"  - {name}")
        return None

    forms = find_result.get("forms") or []
    if not forms:
        print("接口返回 found=True 但 forms 为空，无法继续。")
        return None

    form = forms[0]
    process_code = str(form.get("processCode") or "")
    schema = form.get("schema")

    print(f"找到表单：{form.get('name')}（匹配数 {find_result.get('matchCount')}）")
    print(f"processCode：{process_code or '无'}")

    support = form.get("submissionSupport") or {}
    if support:
        print(
            "提交方式："
            f"{support.get('mode')}（autoSubmit={support.get('autoSubmit')}）"
        )
        suite_types = support.get("suiteTypes") or []
        if suite_types:
            print(f"套件类型：{' / '.join(str(item) for item in suite_types)}")
        if support.get("clientUrl"):
            print(f"客户端提交地址：{support.get('clientUrl')}")

    if not schema or not schema.get("success"):
        print(f"\nschema 获取失败：{form.get('schemaError') or '未知错误'}")
        return None

    print()
    print_control_summary(schema)
    return form, schema


def step2_collect_form_values(
    form: dict[str, Any],
    schema: dict[str, Any],
) -> dict[str, Any] | None:
    """第二步：获取用户输入参数。

    返回：
        成功：form_values
        取消/不支持：None
    """
    support = form.get("submissionSupport") or {}
    auto_submit = support.get("autoSubmit", True)
    form_values = dict(FORM_VALUES)

    # 只有普通表单才需要交互输入；假勤/业务套件会直接走客户端提示。
    if MANUAL_INPUT and auto_submit:
        try:
            form_values = collect_manual_values(schema, form_values)
        except UnsupportedControlError as exc:
            print(f"\n无法继续：{exc}")
            return None
        except (EOFError, KeyboardInterrupt):
            print("\n已取消输入。")
            return None

    # 整张表单没有必填字段时，form_values 可能为空；
    # 第三步会自动改用 auto_fill_missing=True，避免空 formComponentValues。
    if MANUAL_INPUT and auto_submit and not form_values:
        print(
            "\n该表单没有必填字段，也没有预先提供 FORM_VALUES；"
            "将使用工具的自动填充测试值提交。"
        )

    # 提交前确认，避免误触真实创建。
    if MANUAL_INPUT and CONFIRM_BEFORE_SUBMIT and auto_submit:
        print("\n即将提交的表单值：")
        if form_values:
            for key, value in form_values.items():
                print(f"  {key} = {value!r}")
        else:
            print("  （无，将使用工具的自动填充测试值）")
        print("（如果该表单有必选自选审批人/抄送人，提交后会再提示 userId）")
        try:
            answer = input(
                "\n确认提交？输入 y 继续，其他退出："
            ).strip().lower()
        except (EOFError, KeyboardInterrupt):
            print("\n已取消。")
            return None
        if answer != "y":
            print("已取消。")
            return None

    return form_values


async def step3_submit_form(
    submit_tool_obj: Any,
    form: dict[str, Any],
    schema: dict[str, Any],
    form_values: dict[str, Any],
) -> dict[str, Any] | None:
    """第三步：调用通用提交工具，打印并解释结果。"""
    print("\n" + "=" * 88)
    print("③ 自动提交表单（通用工具）")
    print("=" * 88)

    # 手动模式下如果 form_values 为空，自动填充一次：
    # 否则钉钉会返回 400 MissingformComponentValues。
    if not MANUAL_INPUT:
        auto_fill_missing = AUTO_FILL_MISSING
    else:
        auto_fill_missing = not form_values

    target_select_actioners: list[dict[str, Any]] = []
    submit_result: dict[str, Any] | None = None
    max_attempts = 3

    for attempt in range(1, max_attempts + 1):
        submit_args = {
            "form_name": form.get("name") or TARGET_FORM_NAME,
            "process_code": str(form.get("processCode") or ""),
            "originator_user_id": ORIGINATOR_USER_ID,
            "dept_id": ORIGINATOR_DEPT_ID,
            "form_values": form_values,
            "schema": schema,
            "auto_fill_missing": auto_fill_missing,
            "confirmed": SUBMIT_CONFIRMED,
            "target_select_actioners": target_select_actioners or None,
        }

        try:
            submit_result = parse_tool_result(
                await submit_tool_obj.ainvoke(submit_args)
            )
        except Exception as exc:  # noqa: BLE001
            print(f"调用提交工具异常：{exc}")
            if not SUBMIT_CONFIRMED:
                print("（这是预期的护栏：confirmed=False 时工具会拒绝真正提交）")
            return None

        # 流程预测发现必选自选审批人/抄送人：提示输入后重新提交。
        if submit_result.get("stage") != "need_approvers":
            break

        nodes = submit_result.get("targetSelectNodes") or []
        if not nodes:
            print("该表单需要选择审批人/抄送人，但工具没有返回节点信息。")
            return None

        try:
            actioners = prompt_target_select_actioners(nodes)
        except (EOFError, KeyboardInterrupt):
            print("\n已取消。")
            return None

        if not actioners:
            return None

        target_select_actioners.extend(actioners)
        print("\n已补充审批人/抄送人，正在重新提交...")

    if submit_result is None:
        return None

    if submit_result.get("stage") == "need_approvers":
        print("多次提交仍需要审批人/抄送人，已停止。")
        return None

    show("提交结果", submit_result)

    skipped = submit_result.get("skippedControls") or []
    if skipped:
        print("已跳过的选填套件控件（不填也可提交）：")
        for item in skipped:
            print(f"  - [{item.get('componentName')}] {item.get('control')}")
        print()

    stage = submit_result.get("stage")

    if submit_result.get("submitted"):
        print(f"提交成功，instanceId：{submit_result.get('instanceId')}")
    elif stage == "unsupported_suite":
        print("该表单包含钉钉业务/假勤套件控件，通用接口不能自动提交。")
        suite_types = submit_result.get("suiteTypes") or []
        if suite_types:
            print(f"套件类型：{' / '.join(str(item) for item in suite_types)}")
        for reason in submit_result.get("reasons") or []:
            print(
                f"  - [{reason.get('componentName')}] "
                f"{reason.get('control')}：{reason.get('reason')}"
            )
        client_url = submit_result.get("clientUrl") or form.get("url")
        if client_url:
            print(f"请在钉钉客户端提交：{client_url}")
    elif stage == "precheck":
        print("预检不通过：该表单无法通过公开接口自动提交。")
        for reason in submit_result.get("reasons") or []:
            print(
                f"  - [{reason.get('componentName')}] "
                f"{reason.get('control')}：{reason.get('reason')}"
            )
    elif stage == "confirm":
        print("预检通过，可以提交。")
        print("当前 SUBMIT_CONFIRMED=False，未真正提交。")
        print(
            "若确认要真实创建审批，请把顶部 SUBMIT_CONFIRMED 改为 True 再运行。"
        )
    else:
        print(f"提交失败，stage：{stage}")
        if submit_result.get("reason"):
            print(f"原因：{submit_result.get('reason')}")
        elif submit_result.get("error"):
            print(f"原因：{submit_result.get('error')}")

    return submit_result


async def main() -> None:
    """启动 MCP Server，然后依次执行三步。"""
    configure_console_utf8()

    if (
        not DINGTALK_CLIENT_ID
        or not DINGTALK_CLIENT_SECRET
        or DINGTALK_CLIENT_ID.startswith("请填写")
        or DINGTALK_CLIENT_SECRET.startswith("请填写")
    ):
        raise RuntimeError(
            "请先在 Client 文件顶部填写 DINGTALK_CLIENT_ID 和 "
            "DINGTALK_CLIENT_SECRET。"
        )

    if not Path(MCP_SERVER_PATH).is_file():
        raise FileNotFoundError(f"找不到 MCP Server 文件：{MCP_SERVER_PATH}")

    env = dict(os.environ)
    env["DINGTALK_CLIENT_ID"] = DINGTALK_CLIENT_ID
    env["DINGTALK_CLIENT_SECRET"] = DINGTALK_CLIENT_SECRET
    env["PYTHONIOENCODING"] = "utf-8"
    env["FASTMCP_LOG_LEVEL"] = "ERROR"

    mcp_config = {
        "dingtalk_general_form": {
            "command": sys.executable,
            "args": [MCP_SERVER_PATH],
            "transport": "stdio",
            "env": env,
        }
    }

    print("=" * 88)
    print("钉钉通用表单：查询 + 输入 + 提交")
    print("=" * 88)
    print(f"目标表单：{TARGET_FORM_NAME}")
    print(
        "真实提交："
        + ("是" if SUBMIT_CONFIRMED else "否（confirmed=False，仅预检）")
    )
    print(f"终端交互输入：{'是' if MANUAL_INPUT else '否'}")
    print("\n正在启动钉钉通用表单 MCP Server...")

    client = MultiServerMCPClient(mcp_config)
    tools = await client.get_tools()

    print("\n已加载 MCP 工具：")
    for tool in tools:
        print(f"- {tool.name}")

    find_tool_obj = find_tool(tools, "dingtalk_find_approval_form_by_name")
    submit_tool_obj = find_tool(tools, "dingtalk_submit_general_form")

    # 第一步：查询审批表单
    found = await step1_find_form(find_tool_obj)
    if found is None:
        return

    form, schema = found

    # 第二步：获取用户输入参数
    form_values = step2_collect_form_values(form, schema)
    if form_values is None:
        return

    # 第三步：自动提交表单
    await step3_submit_form(
        submit_tool_obj=submit_tool_obj,
        form=form,
        schema=schema,
        form_values=form_values,
    )


if __name__ == "__main__":
    asyncio.run(main())
