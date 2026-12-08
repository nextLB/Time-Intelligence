import asyncio
import json
import sys
from pathlib import Path
from typing import Any

from langchain_mcp_adapters.client import MultiServerMCPClient


# ==================== 配置区 ====================

DINGTALK_CLIENT_ID = "dingwhe0uqdkqbozi33g"
DINGTALK_CLIENT_SECRET = "Jb62fhFXPku0BHzj7e6s_U5oN7dSQfqcPULtq8i-2awi5NVzedjlZVSDB4U_yq6O"

# 要查询待审批任务的账号
TARGET_USER_ID = "025861424151672834"
TARGET_USER_NAME = "刘博"

# 标准版只能按审批模板查询
PROCESS_CODES = [
    "PROC-9D512414-00B1-488C-A88D-B2EAB44872B0",
]

# 查询最近多少天的运行中实例，最大 120
QUERY_DAYS = 120

# MCP Server 与本文件放在同一目录
MCP_SERVER_PATH = str(
    Path(__file__).resolve().with_name(
        "dingtalk_approval_action_mcp.py"
    )
)


# ==================== 辅助函数 ====================

def parse_tool_result(result: Any) -> dict[str, Any]:
    """
    解析 MCP 返回结果。
    工具执行失败时保留原始错误文本，不抛异常。
    """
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
        return {
            "success": False,
            "error": "MCP 工具返回了空内容",
        }

    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        # MCP 工具抛异常时，返回的是普通错误文本
        return {
            "success": False,
            "error": text,
        }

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


def display_value(value: Any) -> str:
    if value is None:
        return ""

    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, indent=2)

    return str(value)


def print_pending_item(index: int, item: dict[str, Any]) -> None:
    print("=" * 72)
    print(f"[{index}] {item.get('title') or '无标题'}")
    print(f"任务 ID：{item.get('taskId')}")
    print(f"实例 ID：{item.get('processInstanceId')}")
    print(f"发起人 userId：{item.get('originatorUserId') or '无'}")
    print(f"发起部门：{item.get('originatorDeptName') or '无'}")
    print(f"任务创建时间：{item.get('taskCreateTime') or '无'}")

    form_values = item.get("formComponentValues") or []

    print("表单内容：")

    if not form_values:
        print("  未返回表单字段")
    else:
        for component in form_values:
            name = component.get("name") or "未命名字段"
            value = display_value(component.get("value"))
            print(f"  · {name}：{value or '空'}")

    if item.get("pcUrl"):
        print(f"PC 详情：{item['pcUrl']}")


async def query_pending(
    list_tool: Any,
) -> list[dict[str, Any]]:
    """查询待审批任务，失败时直接抛出真实错误。"""
    list_result = parse_tool_result(
        await list_tool.ainvoke(
            {
                "user_id": TARGET_USER_ID,
                "process_codes": PROCESS_CODES,
                "days": QUERY_DAYS,
            }
        )
    )

    if not list_result.get("success"):
        raise RuntimeError(
            "查询待审批任务失败：\n"
            f"{list_result.get('error')}"
        )

    return list_result.get("items") or []


# ==================== 主程序 ====================

async def main() -> None:
    mcp_config = {
        "dingtalk_approval_action": {
            "command": sys.executable,
            "args": [MCP_SERVER_PATH],
            "transport": "stdio",
            "env": {
                "DINGTALK_CLIENT_ID": DINGTALK_CLIENT_ID,
                "DINGTALK_CLIENT_SECRET": DINGTALK_CLIENT_SECRET,
            },
        }
    }

    print("正在启动审批操作 MCP Server...")

    client = MultiServerMCPClient(mcp_config)
    tools = await client.get_tools()

    print("\n已加载工具：")
    for tool in tools:
        print(f"- {tool.name}")

    list_tool = find_tool(tools, "dingtalk_list_pending_approvals")
    execute_tool = find_tool(tools, "dingtalk_execute_approval_task")

    print(
        f"\n正在查询 {TARGET_USER_NAME} "
        f"最近 {QUERY_DAYS} 天的待审批任务..."
    )

    items = await query_pending(list_tool)

    if not items:
        print("\n当前没有找到待审批任务。")
        return

    print(f"\n共找到 {len(items)} 条待审批任务：\n")

    for index, item in enumerate(items, start=1):
        print_pending_item(index, item)

    print("=" * 72)

    # ---------- 选择任务 ----------
    while True:
        selection = input(
            "\n请输入要处理的序号，输入 q 退出："
        ).strip()

        if selection.lower() == "q":
            print("已退出，没有执行任何审批操作。")
            return

        try:
            selected_index = int(selection)

            if 1 <= selected_index <= len(items):
                break

        except ValueError:
            pass

        print("序号无效，请重新输入。")

    selected = items[selected_index - 1]

    print("\n已选择：")
    print_pending_item(selected_index, selected)

    # ---------- 选择操作 ----------
    while True:
        action = input(
            "\n请选择操作：1=同意，2=拒绝，q=取消："
        ).strip()

        if action.lower() == "q":
            print("已取消，没有执行任何审批操作。")
            return

        if action == "1":
            result = "agree"
            action_name = "同意"
            confirm_text = "确认同意"
            break

        if action == "2":
            result = "refuse"
            action_name = "拒绝"
            confirm_text = "确认拒绝"
            break

        print("操作选项无效，请重新输入。")

    remark = input(
        f"\n请输入{action_name}意见，可直接回车："
    ).strip()

    # ---------- 二次确认 ----------
    print("\n" + "!" * 72)
    print(f"即将真实{action_name}任务：{selected.get('title')}")
    print(f"任务 ID：{selected.get('taskId')}")
    print(f"实例 ID：{selected.get('processInstanceId')}")
    print(f"审批人：{TARGET_USER_NAME}")
    print(f"审批意见：{remark or '无'}")
    print("!" * 72)

    confirmation = input(
        f"\n如确定执行，请完整输入“{confirm_text}”："
    ).strip()

    if confirmation != confirm_text:
        print("确认文字不匹配，已取消，没有执行操作。")
        return

    # ---------- 执行 ----------
    execute_result = parse_tool_result(
        await execute_tool.ainvoke(
            {
                "process_instance_id": selected["processInstanceId"],
                "task_id": int(selected["taskId"]),
                "actioner_user_id": TARGET_USER_ID,
                "result": result,
                "remark": remark,
                "confirmed": True,
            }
        )
    )

    print("\nMCP 工具执行结果：")
    print(
        json.dumps(
            execute_result,
            ensure_ascii=False,
            indent=2,
            default=str,
        )
    )

    if not execute_result.get("success"):
        print("\n操作没有成功，请根据上面的 error / rawResponse 排查。")
        return

    print(f"\n任务已成功{action_name}。")

    # ---------- 刷新列表 ----------
    remaining = await query_pending(list_tool)

    print(f"刷新后剩余待审批任务：{len(remaining)} 条")


if __name__ == "__main__":
    asyncio.run(main())
