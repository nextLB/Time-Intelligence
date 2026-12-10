"""
文件名: dingtalk_mcp_inventory.py
用途: 盘点钉钉 MCP 的全部可用工具，并按 OA审批 / 考勤 分类汇总，为 Agent 构建提供决策依据
"""

import asyncio
import json
from datetime import datetime, time

from langchain_mcp_adapters.client import MultiServerMCPClient

# ========== 配置区 ==========
DINGTALK_CLIENT_ID = "dingwhe0uqdkqbozi33g"
DINGTALK_CLIENT_SECRET = "Jb62fhFXPku0BHzj7e6s_U5oN7dSQfqcPULtq8i-2awi5NVzedjlZVSDB4U_yq6O"

# 激活尽可能多的 profile，以获取最完整的工具清单
# 如果只想看特定模块，可以改为 "dingtalk-contacts,dingtalk-checkin" 等
ACTIVE_PROFILES = "ALL"  


def classify_tool(tool_name: str, description: str = "") -> str:
    """
    根据工具名称和描述进行业务域分类。
    返回: "OA审批" / "考勤" / "其他"
    """
    text = (tool_name + " " + description).lower()
    oa_keywords = ["approval", "oa", "flow", "process", "workflow", "审批", "流程"]
    attendance_keywords = ["checkin", "attendance", "考勤", "签到", "打卡"]
    if any(k in text for k in oa_keywords):
        return "OA审批"
    if any(k in text for k in attendance_keywords):
        return "考勤"
    return "其他"


async def main():
    mcp_config = {
        "dingtalk": {
            "command": "npx",
            "args": ["-y", "dingtalk-mcp@latest"],
            "transport": "stdio",
            "env": {
                "DINGTALK_Client_ID": DINGTALK_CLIENT_ID,
                "DINGTALK_Client_Secret": DINGTALK_CLIENT_SECRET,
                "ACTIVE_PROFILES": ACTIVE_PROFILES,
            },
        }
    }

    print("⏳ 正在连接钉钉 MCP 并拉取工具清单...\n")
    client = MultiServerMCPClient(mcp_config)
    all_tools = await client.get_tools()

    print(f"✅ 成功获取 {len(all_tools)} 个 MCP 工具\n")

    # ========== 1. 全部工具概览 ==========
    print("=" * 70)
    print("📋 全部 MCP 工具清单")
    print("=" * 70)
    for i, tool in enumerate(all_tools, 1):
        desc = (tool.description or "").split("\n")[0][:80]  # 截取首行描述
        print(f"{i:>2}. {tool.name:<40} | {desc}")

    # ========== 2. 按业务域分类 ==========
    buckets = {"OA审批": [], "考勤": [], "其他": []}
    for tool in all_tools:
        category = classify_tool(tool.name, tool.description or "")
        buckets[category].append(tool)

    print("\n" + "=" * 70)
    print("📊 业务域分类汇总")
    print("=" * 70)
    for cat in ["OA审批", "考勤", "其他"]:
        print(f"\n【{cat}】共 {len(buckets[cat])} 个工具")

    # ========== 3. 重点输出：OA审批 & 考勤 ==========
    for cat in ["OA审批", "考勤"]:
        tools_in_cat = buckets[cat]
        print("\n" + "-" * 70)
        print(f"🎯 【{cat}】详细列表（{len(tools_in_cat)} 个）")
        print("-" * 70)
        if not tools_in_cat:
            print(f"   ⚠️ 当前激活的 profile 下未发现 {cat} 相关工具。")
            print(f"   提示：请检查 ACTIVE_PROFILES 是否包含对应模块，")
            if cat == "考勤":
                print(f"   例如应包含 'dingtalk-checkin'。")
            elif cat == "OA审批":
                print(f"   注意：dingtalk-mcp 官方当前可能未直接提供 OA审批 模块，")
                print(f"   你可能需要寻找专门的 OA MCP Server 或通过开放平台自行封装。")
            continue

        for tool in tools_in_cat:
            # 可用性判断：工具已被成功加载，说明 MCP 连接和基础鉴权已通过
            availability = "✅ 已加载（可用）"
            desc = (tool.description or "无描述").split("\n")[0]
            print(f"  · {tool.name}")
            print(f"    描述: {desc}")
            print(f"    状态: {availability}")
            # 如有更多元数据（如参数 schema），可选择性打印
            # print(f"    参数: {json.dumps(tool.args_schema, ensure_ascii=False)[:200]}")

    # ========== 4. Agent 构建建议 ==========
    print("\n" + "=" * 70)
    print("💡 后续 Agent 构建建议")
    print("=" * 70)

    if buckets["考勤"]:
        print("· 考勤模块已就绪，可直接用于以下 Agent 场景：")
        for tool in buckets["考勤"]:
            print(f"    - 基于 {tool.name} 实现自动打卡查询/考勤统计")
    else:
        print("· 考勤模块暂未发现可用工具。请确认 ACTIVE_PROFILES 中包含 'dingtalk-checkin'，")
        print("  并已在钉钉开放平台申请 qyapi_checkin_read 权限。")

    if buckets["OA审批"]:
        print("· OA审批模块已就绪，可构建审批流自动化 Agent。")
    else:
        print("· OA审批模块在当前 dingtalk-mcp 中未发现。")
        print("  若你的 Agent 需要审批能力，可考虑：")
        print("    1) 检查是否有其他版本的 dingtalk-mcp 包含审批模块；")
        print("    2) 使用钉钉开放平台自行封装审批 API 为 MCP 工具；")
        print("    3) 关注钉钉官方后续是否新增 'dingtalk-approval' 类 profile。")

    print("\n· 其余工具（通讯录、日程、待办、日志等）可作为辅助能力，")
    print("  在 Agent 中按需组合调用。")


if __name__ == "__main__":
    asyncio.run(main())