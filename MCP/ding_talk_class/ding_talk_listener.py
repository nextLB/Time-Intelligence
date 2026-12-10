import asyncio
import json
import sys
from pathlib import Path
from typing import Any

from langchain_mcp_adapters.client import MultiServerMCPClient


# ==================== 配置区 ====================

DINGTALK_CLIENT_ID = "dingwhe0uqdkqbozi33g"
DINGTALK_CLIENT_SECRET = "Jb62fhFXPku0BHzj7e6s_U5oN7dSQfqcPULtq8i-2awi5NVzedjlZVSDB4U_yq6O"

# 发起人信息（按实际填写）
ORIGINATOR_USER_ID = "025861424151672834"
ORIGINATOR_DEPT_ID = 1

# 全工具测试用的默认参数
SEARCH_NAME = "刘博"
DEFAULT_USER_ID = "025861424151672834"
DEFAULT_PROCESS_CODE = "PROC-9D512414-00B1-488C-A88D-B2EAB44872B0"
QUERY_DAYS = 120
MAX_RESULTS = 100
PENDING_PROCESS_LIMIT = 10

# 是否允许真实执行写操作（发起审批 / 同意拒绝）
# False（默认）：写操作一律传 confirmed=False，只验证工具加载与参数校验，不会改动钉钉数据。
# True：会真实发起审批、真实同意/拒绝第一条待办，请谨慎确认后再改。
ALLOW_WRITE_OPERATIONS = False


class DingTalkListener:
    mcp_config: dict[str, dict[str, Any]] = {}
    client: MultiServerMCPClient | None = None
    tools: list[Any] = []

    @classmethod
    def configure_mcp(
        cls,
        *,
        server_name: str,
        command: str = sys.executable,
        args: list[str] | None = None,
        client_id: str,
        client_secret: str,
        transport: str = "stdio",
        env: dict[str, str] | None = None,
    ) -> dict[str, dict[str, Any]]:
        """配置钉钉 MCP 服务连接信息，供后续统一调用复用。"""
        merged_env = {
            "DINGTALK_CLIENT_ID": client_id,
            "DINGTALK_CLIENT_SECRET": client_secret,
            **(env or {}),
        }
        cls.mcp_config = {
            server_name: {
                "command": command,
                "args": args or [],
                "transport": transport,
                "env": merged_env,
            }
        }
        return cls.mcp_config

    @classmethod
    async def init_mcp_client(cls) -> list[Any]:
        """初始化 MCP Client，并获取工具列表。"""
        if not cls.mcp_config:
            raise RuntimeError("mcp_config 未配置，请先调用 configure_mcp()")
        cls.client = MultiServerMCPClient(cls.mcp_config)
        cls.tools = await cls.client.get_tools()
        return cls.tools

    @classmethod
    def get_tool(cls, name: str) -> Any:
        """按名称从已加载的 MCP 工具中查找并返回工具。"""
        if not cls.tools:
            raise RuntimeError("tools 为空，请先调用 init_mcp_client()")

        for tool in cls.tools:
            if tool.name == name:
                return tool

        raise RuntimeError(
            f"未找到工具：{name}\n"
            f"当前工具：{[tool.name for tool in cls.tools]}"
        )


# ==================== 测试辅助函数 ====================

def parse_result(result: Any) -> Any:
    """把 MCP 工具返回值尽量解析成 Python 对象（dict / list / str）。"""
    if hasattr(result, "content"):
        result = result.content

    if isinstance(result, dict):
        return result

    if isinstance(result, list):
        texts: list[str] = []
        for block in result:
            if isinstance(block, dict) and block.get("text"):
                texts.append(str(block["text"]))
            elif hasattr(block, "text") and block.text:
                texts.append(str(block.text))
        text = "\n".join(texts).strip()
    elif isinstance(result, str):
        text = result.strip()
    else:
        return result

    if not text:
        return {}

    try:
        return json.loads(text)
    except (json.JSONDecodeError, TypeError):
        return text


def show(title: str, data: Any) -> None:
    """打印某个工具的结果（过长时截断）。"""
    print("-" * 72)
    print(title)
    print("-" * 72)
    if isinstance(data, (dict, list)):
        text = json.dumps(data, ensure_ascii=False, indent=2, default=str)
    else:
        text = str(data)
    if len(text) > 4000:
        text = text[:4000] + f"\n...（已截断，原长度 {len(text)}）"
    print(text)
    print()


async def call_tool(
    tools_by_name: dict[str, Any],
    name: str,
    arguments: dict[str, Any],
) -> Any:
    """按名调用一个工具；缺工具或异常都不中断后续测试。"""
    print("\n" + "=" * 72)
    print(f"▶ 调用工具：{name}")
    print(f"  参数：{json.dumps(arguments, ensure_ascii=False, default=str)}")

    tool = tools_by_name.get(name)
    if tool is None:
        print(f"  [跳过] 未加载到工具：{name}")
        return None

    try:
        result = await tool.ainvoke(arguments)
    except Exception as exc:  # noqa: BLE001
        print(f"  [异常] {exc}")
        return None

    parsed = parse_result(result)
    show("  [结果]", parsed)
    return parsed


# ==================== 主程序：串联调用全部工具 ====================

async def main():
    DingTalkListener.configure_mcp(
        server_name="dingtalk_tools",
        command=sys.executable,
        args=[str(Path(__file__).resolve().with_name("ding_talk_mcp_tools.py"))],
        client_id=DINGTALK_CLIENT_ID,
        client_secret=DINGTALK_CLIENT_SECRET,
        env={
            "PYTHONIOENCODING": "utf-8",
            "FASTMCP_LOG_LEVEL": "ERROR",
        },
    )
    tools = await DingTalkListener.init_mcp_client()
    tools_by_name = {tool.name: tool for tool in tools}

    print("=" * 72)
    print(f"已加载工具（{len(tools)} 个）：{[t.name for t in tools]}")
    print(f"写操作真实执行：{'是' if ALLOW_WRITE_OPERATIONS else '否（confirmed=False）'}")
    print("=" * 72)

    # ---------- 1. 按姓名搜索用户 ----------
    search = await call_tool(
        tools_by_name,
        "dingtalk_search_user_by_name",
        {
            "query_word": SEARCH_NAME,
            "offset": 0,
            "size": 20,
            "full_match_field": 1,
        },
    )
    user_ids = (search or {}).get("userIds") or []
    user_id = user_ids[0] if user_ids else DEFAULT_USER_ID
    print(f"→ 选用 userId：{user_id}")

    # ---------- 2. 查询用户详情（含部门） ----------
    detail = await call_tool(
        tools_by_name,
        "dingtalk_get_user_detail",
        {"user_id": user_id, "language": "zh_CN"},
    )
    dept_ids = (detail or {}).get("departmentIds") or []
    dept_id = dept_ids[0] if dept_ids else ORIGINATOR_DEPT_ID
    print(f"→ 选用 dept_id：{dept_id}")

    # ---------- 3. 列出用户可见审批模板 ----------
    templates = await call_tool(
        tools_by_name,
        "dingtalk_list_user_visible_approval_templates",
        {
            "user_id": user_id,
            "max_results": MAX_RESULTS,
            "next_token": 0,
            "include_raw": False,
        },
    )
    process_codes = (templates or {}).get("processCodes") or []
    process_code = process_codes[0] if process_codes else DEFAULT_PROCESS_CODE
    print(f"→ 可见模板数：{len(process_codes)}，选用 processCode：{process_code}")

    # ---------- 4. 取表单 schema ----------
    await call_tool(
        tools_by_name,
        "dingtalk_get_approval_form_schema",
        {"process_code": process_code, "include_raw": False},
    )

    # ---------- 5. 查询待审批任务 ----------
    pending_codes = (process_codes or [DEFAULT_PROCESS_CODE])[:PENDING_PROCESS_LIMIT]
    pending = await call_tool(
        tools_by_name,
        "dingtalk_list_pending_approvals",
        {
            "user_id": user_id,
            "process_codes": pending_codes,
            "days": QUERY_DAYS,
        },
    )
    items = (pending or {}).get("items") or []
    print(f"→ 待审批任务数：{len(items)}")

    # ---------- 6. 同意/拒绝（默认 confirmed=False，仅验证护栏） ----------
    if items:
        first = items[0]
        try:
            task_id = int(first.get("taskId") or 0)
        except (TypeError, ValueError):
            task_id = 0
        exec_args = {
            "process_instance_id": str(first.get("processInstanceId") or ""),
            "task_id": task_id,
            "actioner_user_id": user_id,
            "result": "agree",
            "remark": "",
            "confirmed": ALLOW_WRITE_OPERATIONS,
        }
    else:
        print("\n（当前无待办，使用占位参数测试 execute_approval_task）")
        exec_args = {
            "process_instance_id": "test-instance-id",
            "task_id": 0,
            "actioner_user_id": user_id,
            "result": "agree",
            "remark": "",
            "confirmed": False,
        }
    await call_tool(tools_by_name, "dingtalk_execute_approval_task", exec_args)

    # ---------- 7. 发起测试审批（默认 confirmed=False，仅验证护栏） ----------
    await call_tool(
        tools_by_name,
        "dingtalk_submit_test_form_one",
        {
            "originator_user_id": user_id,
            "dept_id": dept_id,
            "reason": "MCP 全工具测试-申请事由",
            "test_note": "MCP 全工具测试-测试说明",
            "confirmed": ALLOW_WRITE_OPERATIONS,
        },
    )

    # ---------- 汇总 ----------
    print("=" * 72)
    print("全部工具测试流程结束。")
    print(f"共加载 {len(tools)} 个工具，逐个调用完成。")
    if not ALLOW_WRITE_OPERATIONS:
        print("提示：两个写操作以 confirmed=False 调用，属预期“拒绝执行”，未改动钉钉数据。")
        print("      如需真实验证写操作，把文件顶部 ALLOW_WRITE_OPERATIONS 改为 True。")
    print("=" * 72)


if __name__ == "__main__":
    asyncio.run(main())
