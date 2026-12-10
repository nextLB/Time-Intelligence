import asyncio
import sys

from langchain_mcp_adapters.client import MultiServerMCPClient


# ==================== 配置区 ====================

DINGTALK_CLIENT_ID = "dingwhe0uqdkqbozi33g"
DINGTALK_CLIENT_SECRET = "Jb62fhFXPku0BHzj7e6s_U5oN7dSQfqcPULtq8i-2awi5NVzedjlZVSDB4U_yq6O"

ORIGINATOR_USER_ID = "025861424151672834"
ORIGINATOR_DEPT_ID = 1

from pathlib import Path

MCP_SERVER_PATH = str(
    Path(__file__).resolve().with_name(
        "dingtalk_approval_mcp.py"
    )
)



# ==================== 主程序 ====================

async def main():
    mcp_config = {
        "dingtalk_approval": {
            "command": sys.executable,
            "args": [MCP_SERVER_PATH],
            "transport": "stdio",
            "env": {
                # 这里不再读取 os.environ
                # 直接把上面的硬编码凭证传给 MCP Server
                "DINGTALK_CLIENT_ID": DINGTALK_CLIENT_ID,
                "DINGTALK_CLIENT_SECRET": DINGTALK_CLIENT_SECRET,
            },
        }
    }

    print("Starting MCP Server and loading tools...")

    client = MultiServerMCPClient(mcp_config)
    tools = await client.get_tools()

    print("\nLoaded MCP tools:")

    for tool in tools:
        print(f"- {tool.name}")

    start_approval_tool = next(
        (
            tool
            for tool in tools
            if tool.name == "dingtalk_start_test_approval"
        ),
        None,
    )

    if start_approval_tool is None:
        raise RuntimeError(
            "Tool not found: dingtalk_start_test_approval"
        )

    print("\nStarting test approval...")
    print(f"Originator userId: {ORIGINATOR_USER_ID}")
    print(f"Originator deptId: {ORIGINATOR_DEPT_ID}")
    print("Using the fixed approver configured in the template.")

    # 注意：这里会真实创建一条钉钉审批实例
    result = await start_approval_tool.ainvoke(
        {
            "originator_user_id": ORIGINATOR_USER_ID,
            "dept_id": ORIGINATOR_DEPT_ID,
            "reason": "MCP 自定义工具联调测试",
            "test_note": (
                "如果你在钉钉中收到这条审批，"
                "说明 MCP Client、MCP Server、accessToken "
                "以及钉钉审批接口均已调用成功。"
            ),
            "confirmed": True,
        }
    )

    print("\nTool invocation result:")
    print(result)


if __name__ == "__main__":
    asyncio.run(main())
