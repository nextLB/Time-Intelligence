#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""钉钉外出审批 MCP 测试客户端。

用法：
    # 只读预检（不创建审批单）
    python test_dingtalk_go_out_client.py

    # 真实创建外出表单
    python test_dingtalk_go_out_client.py --execute --yes

流程：
    1. 启动同目录的 dingtalk_go_out_mcp.py（stdio MCP Server）
    2. 调用 dingtalk_take_a_go_out（confirmed=False）
    3. 如果返回 need_approver，终端列出候选人并输入编号
    4. 拿到 confirm 后，--execute --yes 时真实创建
    5. 可用 --skip-approver 跳过审批人，只提交表单
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from langchain_mcp_adapters.client import MultiServerMCPClient


SERVER_PATH = str(
    Path(__file__).resolve().with_name("dingtalk_go_out_mcp.py")
)

DEFAULT_USER_ID = "025861424151672834"
DEFAULT_DEPT_ID = 1
DEFAULT_PROCESS_CODE = "PROC-3E37F786-0594-44D6-84D0-890A85EF494C"
DEFAULT_COMPANY = "安徽四周围环保科技有限公司"
DEFAULT_REASON = "MCP外出连通性测试，请忽略"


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


def parse_tool_result(result: Any) -> dict:
    if hasattr(result, "content"):
        result = result.content

    if isinstance(result, dict):
        return result

    if isinstance(result, str):
        text = result.strip()
    elif isinstance(result, list):
        texts = []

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
        return {"success": False, "error": "MCP 工具返回空内容"}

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
    for tool in tools:
        if tool.name == name:
            return tool

    raise RuntimeError(
        f"未找到工具：{name}\n"
        f"当前工具：{[tool.name for tool in tools]}"
    )


def load_credentials_from_env_file() -> tuple[str, str]:
    env_id = os.getenv("DINGTALK_CLIENT_ID", "").strip()
    env_secret = os.getenv("DINGTALK_CLIENT_SECRET", "").strip()

    if env_id and env_secret:
        return env_id, env_secret

    env_file = Path(r"D:\Agent\Datasets\User_Accounts\.env")

    if not env_file.exists():
        return "", ""

    values: dict[str, str] = {}

    try:
        text = env_file.read_text(encoding="utf-8-sig", errors="ignore")
    except OSError:
        return "", ""

    for line in text.splitlines():
        line = line.strip()

        if not line or line.startswith("#") or "=" not in line:
            continue

        key, value = line.split("=", 1)
        values[key.strip()] = value.strip().strip("\"'")

    return (
        values.get("DINGTALK_CLIENT_ID", "").strip(),
        values.get("DINGTALK_CLIENT_SECRET", "").strip(),
    )


def next_weekday(days_ahead: int = 7) -> date:
    target = date.today() + timedelta(days=days_ahead)

    while target.weekday() >= 5:
        target += timedelta(days=1)

    return target


def default_times() -> tuple[str, str]:
    target = next_weekday()
    return f"{target.isoformat()} 09:00", f"{target.isoformat()} 10:00"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "钉钉外出审批 MCP 测试客户端。"
            "默认只读；--execute --yes 才真实创建。"
        )
    )

    parser.add_argument("--user-id", default=DEFAULT_USER_ID)
    parser.add_argument("--dept-id", type=int, default=DEFAULT_DEPT_ID)
    parser.add_argument("--process-code", default=DEFAULT_PROCESS_CODE)
    parser.add_argument("--template-keyword", default="外出")
    parser.add_argument("--company", default=DEFAULT_COMPANY)
    parser.add_argument("--go-out-type", default="")
    parser.add_argument("--start", default="")
    parser.add_argument("--end", default="")
    parser.add_argument("--reason", default=DEFAULT_REASON)
    parser.add_argument("--traveler-user-ids", default="")
    parser.add_argument("--approver-user-ids", default="")
    parser.add_argument(
        "--actioner-field",
        choices=("actionerUserIds", "actionerStaffIds"),
        default="actionerUserIds",
        help="公开 API 用 actionerUserIds；dws 网关用 actionerStaffIds",
    )
    parser.add_argument("--corp-id", default=os.getenv("DINGTALK_CORP_ID", "").strip())
    parser.add_argument("--duration-hour", type=float, default=0.0)
    parser.add_argument("--duration-day", type=float, default=0.0)
    parser.add_argument("--compressed-value", default="")
    parser.add_argument(
        "--duration-ext-mode",
        choices=("minimal", "none", "custom", "generated"),
        default="generated",
    )
    parser.add_argument("--duration-ext-value", default="")
    parser.add_argument("--shift-start", default="08:30")
    parser.add_argument("--shift-end", default="17:30")
    parser.add_argument("--shift-duration-mins", type=int, default=540)
    parser.add_argument("--work-time-minutes", type=int, default=480)
    parser.add_argument(
        "--skip-approver",
        action="store_true",
        help="不提交 targetSelectActioners，先只创建表单，审批人稍后手动选",
    )
    parser.add_argument(
        "--include-empty-controls",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="隐藏控件和空图片也提交 value=''（默认开启，可用 --no-include-empty-controls 关闭）",
    )
    parser.add_argument(
        "--duration-value-as-string",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="duration 的 value 使用字符串（默认开启，可用 --no-duration-value-as-string 关闭）",
    )
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--yes", action="store_true")
    parser.add_argument("--scan-approvers", action="store_true")
    parser.add_argument("--root-dept-id", type=int, default=0)
    parser.add_argument("--no-prompt", action="store_true")

    return parser.parse_args()


def split_ids(raw: str) -> list[str]:
    return [
        part.strip()
        for part in re.split(r"[,，\s]+", raw)
        if part.strip()
    ]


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






async def call_tool(tool: Any, arguments: dict) -> dict:
    result = await tool.ainvoke(arguments)
    return parse_tool_result(result)


async def main() -> None:
    configure_console_utf8()
    args = parse_args()

    if not Path(SERVER_PATH).is_file():
        raise FileNotFoundError(f"找不到 MCP Server 文件：{SERVER_PATH}")

    client_id, client_secret = load_credentials_from_env_file()

    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env["FASTMCP_LOG_LEVEL"] = "ERROR"

    if client_id and client_secret:
        env["DINGTALK_CLIENT_ID"] = client_id
        env["DINGTALK_CLIENT_SECRET"] = client_secret

    mcp_config = {
        "dingtalk_go_out": {
            "command": sys.executable,
            "args": [SERVER_PATH],
            "transport": "stdio",
            "env": env,
        }
    }

    print("=" * 88)
    print("钉钉外出审批 MCP 测试客户端")
    print("=" * 88)
    print("\n正在启动 MCP Server...")

    client = MultiServerMCPClient(mcp_config)
    tools = await client.get_tools()

    print("\n已加载 MCP 工具：")
    for tool in tools:
        print(f"- {tool.name}")

    take_tool = find_tool(tools, "dingtalk_take_a_go_out")

    if args.scan_approvers:
        scan_tool = find_tool(tools, "dingtalk_scan_go_out_approvers")
        result = await call_tool(
            scan_tool,
            {
                "root_dept_id": args.root_dept_id or args.dept_id,
                "limit": 200,
            },
        )
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return

    start = args.start
    end = args.end

    if not start or not end:
        start, end = default_times()

    approver_ids = split_ids(args.approver_user_ids)
    traveler_ids = split_ids(args.traveler_user_ids)

    common: dict[str, Any] = {
        "originator_user_id": args.user_id,
        "dept_id": args.dept_id,
        "process_code": args.process_code,
        "template_keyword": args.template_keyword,
        "company": args.company,
        "go_out_type": args.go_out_type,
        "start_time": start,
        "end_time": end,
        "reason": args.reason,
        "traveler_user_ids": traveler_ids or None,
        "approver_user_ids": approver_ids or None,
        "actioner_field": args.actioner_field,
        "corp_id": args.corp_id,
        "duration_hour": args.duration_hour,
        "duration_day": args.duration_day,
        "compressed_value": args.compressed_value,
        "duration_ext_mode": args.duration_ext_mode,
        "duration_ext_value": args.duration_ext_value,
        "shift_start": args.shift_start,
        "shift_end": args.shift_end,
        "shift_duration_mins": args.shift_duration_mins,
        "work_time_minutes": args.work_time_minutes,
        "skip_target_select": bool(args.skip_approver),
        "include_empty_controls": bool(args.include_empty_controls),
        "duration_value_as_string": bool(args.duration_value_as_string),
        "confirmed": False,
    }

    print(
        "\n[1/2] 只读预检..."
        "（首次扫描审批人可能需要约 1 分钟）"
    )
    result = await call_tool(take_tool, common)
    stage = result.get("stage")

    if stage == "need_time":
        suggested = result.get("suggested") or {}
        common["start_time"] = suggested.get("start_time") or start
        common["end_time"] = suggested.get("end_time") or end
        result = await call_tool(take_tool, common)
        stage = result.get("stage")

    if stage == "need_company":
        print(json.dumps(result, ensure_ascii=False, indent=2))
        print("\n请用 --company 从上面的 companies 里选择一个公司后重跑。")
        return

    if stage == "need_go_out_type":
        print(json.dumps(result, ensure_ascii=False, indent=2))
        print("\n请用 --go-out-type 从上面的 goOutTypes 里选择一个类型后重跑。")
        return

    if stage == "need_duration_permission":
        print(json.dumps(result, ensure_ascii=False, indent=2))
        print(
            "\n时长接口缺权限；可开通对应权限，"
            "或用 --duration-hour / --duration-day 做测试兜底。"
        )
        return

    if stage == "need_approver":
        candidates = result.get("approverCandidates") or []

        if args.no_prompt:
            print(json.dumps(result, ensure_ascii=False, indent=2))
            print("\n请用 --approver-user-ids 指定审批人后重跑。")
            return

        selected = choose_approvers(candidates)

        if not selected:
            print(json.dumps(result, ensure_ascii=False, indent=2))
            print("\n未选择审批人，已停止。")
            return

        common["approver_user_ids"] = selected
        result = await call_tool(take_tool, common)
        stage = result.get("stage")

    if stage != "confirm":
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return

    print("\n[2/2] 预检完成。")
    print(json.dumps(result, ensure_ascii=False, indent=2))

    if not args.execute:
        print("\n未指定 --execute，未创建审批单。")
        return

    if not args.yes:
        print("\n已指定 --execute，但缺少 --yes，未创建审批单。")
        return

    common["confirmed"] = True

    print("\n[3/3] 真实创建...")
    result = await call_tool(take_tool, common)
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
            print("暂未查到审批任务；请在钉钉客户端确认。")


if __name__ == "__main__":
    asyncio.run(main())
