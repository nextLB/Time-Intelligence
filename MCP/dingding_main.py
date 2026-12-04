"""
文件名: dingtalk_checkin_direct.py
用途: 直接调用钉钉 MCP 工具，获取自己的 userId 并查询今日签到记录
"""

import asyncio
from datetime import datetime, time

from langchain_mcp_adapters.client import MultiServerMCPClient

DINGTALK_CLIENT_ID = ""
DINGTALK_CLIENT_SECRET = ""


def get_today_ms_range():
    """返回今天 00:00:00 和 23:59:59 的 Unix 毫秒时间戳"""
    today_start = datetime.combine(datetime.today(), time.min)
    today_end = datetime.combine(datetime.today(), time.max)
    return int(today_start.timestamp() * 1000), int(today_end.timestamp() * 1000)


async def main():
    mcp_config = {
        "dingtalk": {
            "command": "npx",
            "args": ["-y", "dingtalk-mcp@latest"],
            "transport": "stdio",
            "env": {
                "DINGTALK_Client_ID": DINGTALK_CLIENT_ID,
                "DINGTALK_Client_Secret": DINGTALK_CLIENT_SECRET,
                "ACTIVE_PROFILES": "dingtalk-contacts,dingtalk-checkin",
            },
        }
    }
    client = MultiServerMCPClient(mcp_config)
    all_tools = await client.get_tools()
    tool_map = {t.name: t for t in all_tools}

    print(f"✅ 获取到 {len(all_tools)} 个工具")

    # ========== 第一步：获取 userId ==========
    # 方式 A：按姓名搜索（替换为你的姓名）
    my_name = "刘博"
    result = await tool_map["searchUser"].ainvoke({"queryWord": my_name, "fullMatchField": 1})
    print(f"\n[searchUser 返回]\n{result}")

    # 方式 B：按手机号获取（替换为你的手机号，更精确）
    # result = await tool_map["getUserIdByMobile"].ainvoke({"mobile": "你的手机号"})
    # print(f"\n[getUserIdByMobile 返回]\n{result}")

    # 手动从结果中提取 userId（根据实际返回结构调整）
    # 假设返回是 JSON 字符串，包含 userId 字段
    # user_id = json.loads(result)["userId"]  # 请根据实际输出修改
    user_id = "替换为上面打印出来的 userId"  # ← 先运行上面，拿到 userId 后填这里

    if not user_id or user_id.startswith("替换"):
        print("⚠️ 请先从上面的输出中手动提取 userId，填入代码后再运行打卡查询")
        return

    # ========== 第二步：查询今日打卡 ==========
    start_ms, end_ms = get_today_ms_range()
    print(f"\n今日时间范围: {start_ms} ~ {end_ms}")

    checkin_params = {
        "userid_list": user_id,
        "start_time": start_ms,
        "end_time": end_ms,
        "cursor": 0,
        "size": 100,
    }
    checkin_result = await tool_map["getUserCheckinRecords"].ainvoke(checkin_params)
    print(f"\n[打卡记录返回]\n{checkin_result}")


if __name__ == "__main__":
    asyncio.run(main())