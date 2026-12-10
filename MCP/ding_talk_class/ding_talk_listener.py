import asyncio
import sys
from typing import Any

from langchain_mcp_adapters.client import MultiServerMCPClient


# ==================== 配置区 ====================

DINGTALK_CLIENT_ID = "dingwhe0uqdkqbozi33g"
DINGTALK_CLIENT_SECRET = "Jb62fhFXPku0BHzj7e6s_U5oN7dSQfqcPULtq8i-2awi5NVzedjlZVSDB4U_yq6O"

# 发起人信息（按实际填写）
ORIGINATOR_USER_ID = "025861424151672834"
ORIGINATOR_DEPT_ID = 1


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


async def main():
    DingTalkListener.configure_mcp(
        server_name="dingtalk_tools",
        command=sys.executable,
        args=[r"D:\Agent\Time_Intelligence\MCP\ding_talk_class\ding_talk_mcp_tools.py"],
        client_id=DINGTALK_CLIENT_ID,
        client_secret=DINGTALK_CLIENT_SECRET,
    )
    tools = await DingTalkListener.init_mcp_client()
    print(f"loaded tools: {[tool.name for tool in tools]}", file=sys.stderr)

    tool = DingTalkListener.get_tool("dingtalk_submit_test_form_one")
    result = await tool.ainvoke(
        {
            "originator_user_id": ORIGINATOR_USER_ID,
            "dept_id": ORIGINATOR_DEPT_ID,
            "reason": "MCP联调测试-申请事由",
            "test_note": "MCP联调测试-测试说明",
            "confirmed": True,
        }
    )
    print(result, file=sys.stderr)


if __name__ == "__main__":
    asyncio.run(main())
