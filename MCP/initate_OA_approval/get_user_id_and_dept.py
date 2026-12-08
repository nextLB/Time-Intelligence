import asyncio
import json
from typing import Any

from langchain_mcp_adapters.client import MultiServerMCPClient


# ==================== 配置区 ====================

DINGTALK_CLIENT_ID = "dingwhe0uqdkqbozi33g"
DINGTALK_CLIENT_SECRET = "Jb62fhFXPku0BHzj7e6s_U5oN7dSQfqcPULtq8i-2awi5NVzedjlZVSDB4U_yq6O"

# 要查询的人员姓名
TARGET_NAME = "刘博"

# 精确匹配姓名
FULL_MATCH = 1


# ==================== 返回结果处理 ====================

def normalize_mcp_result(result: Any) -> Any:
    """将 MCP 返回结果尽量转换为 Python 字典或列表。"""
    if hasattr(result, "content"):
        result = result.content

    if isinstance(result, dict) and "content" in result:
        content = result["content"]
        if isinstance(content, list):
            return normalize_mcp_result(content)

    if isinstance(result, list):
        texts = []

        for block in result:
            if isinstance(block, dict) and "text" in block:
                texts.append(str(block["text"]))
            elif hasattr(block, "text"):
                texts.append(str(block.text))

        if texts and len(texts) == len(result):
            result = "\n".join(texts)
        else:
            return [normalize_mcp_result(item) for item in result]

    for _ in range(2):
        if not isinstance(result, str):
            break

        try:
            result = json.loads(result)
        except json.JSONDecodeError:
            break

    return result


def find_user_ids(data: Any) -> list[str]:
    """从 searchUser 返回结果中递归提取用户 ID。"""
    if isinstance(data, dict):
        for key, value in data.items():
            if key in {"list", "userIdList", "userIds"}:
                if isinstance(value, list):
                    ids = [
                        str(item)
                        for item in value
                        if isinstance(item, (str, int))
                    ]
                    if ids:
                        return ids

        for value in data.values():
            ids = find_user_ids(value)
            if ids:
                return ids

    elif isinstance(data, list):
        for item in data:
            ids = find_user_ids(item)
            if ids:
                return ids

    return []


def find_first_value(data: Any, target_keys: set[str]) -> Any:
    """递归查找指定字段的第一个值。"""
    if isinstance(data, dict):
        for key, value in data.items():
            if key in target_keys and value is not None:
                return value

        for value in data.values():
            found = find_first_value(value, target_keys)
            if found is not None:
                return found

    elif isinstance(data, list):
        for item in data:
            found = find_first_value(item, target_keys)
            if found is not None:
                return found

    return None


def find_department_ids(data: Any) -> list[int]:
    """从用户详情中提取部门 ID。"""
    values = find_first_value(
        data,
        {
            "dept_id_list",
            "deptIdList",
            "department",
        },
    )

    if values is None:
        return []

    # 兼容部门列表被返回为 JSON 字符串的情况
    if isinstance(values, str):
        try:
            values = json.loads(values)
        except json.JSONDecodeError:
            pass

    if not isinstance(values, list):
        values = [values]

    department_ids = []

    for value in values:
        try:
            department_ids.append(int(value))
        except (TypeError, ValueError):
            continue

    return list(dict.fromkeys(department_ids))


def get_tool(tools: list[Any], name: str) -> Any:
    """根据名称获取 MCP 工具。"""
    for tool in tools:
        if tool.name == name:
            return tool

    # 兼容可能存在的工具名前缀
    for tool in tools:
        if tool.name.endswith(f"_{name}"):
            return tool

    raise RuntimeError(
        f"未找到工具：{name}\n"
        f"当前可用工具：{[tool.name for tool in tools]}"
    )


# ==================== 主程序 ====================

async def main():
    mcp_config = {
        "dingtalk": {
            "command": "npx",
            "args": ["-y", "dingtalk-mcp@latest"],
            "transport": "stdio",
            "env": {
                "DINGTALK_Client_ID": DINGTALK_CLIENT_ID,
                "DINGTALK_Client_Secret": DINGTALK_CLIENT_SECRET,
                "ACTIVE_PROFILES": "dingtalk-contacts",
            },
        }
    }

    print("正在连接钉钉 MCP...")

    client = MultiServerMCPClient(mcp_config)
    tools = await client.get_tools()

    search_user = get_tool(tools, "searchUser")
    get_user_detail = get_tool(
        tools,
        "getUserDetailByUserId",
    )

    print(f"\n正在精确搜索：{TARGET_NAME}")

    raw_search_result = await search_user.ainvoke(
        {
            "queryWord": TARGET_NAME,
            "offset": 0,
            "size": 20,
            "fullMatchField": FULL_MATCH,
        }
    )

    search_result = normalize_mcp_result(
        raw_search_result
    )

    user_ids = find_user_ids(search_result)

    if not user_ids:
        print("\n未找到该用户，原始返回：")
        print(
            json.dumps(
                search_result,
                ensure_ascii=False,
                indent=2,
                default=str,
            )
        )
        return

    user_ids = list(dict.fromkeys(user_ids))

    print(f"\n共找到 {len(user_ids)} 个匹配用户")

    records = []

    for index, user_id in enumerate(user_ids, start=1):
        raw_detail_result = await get_user_detail.ainvoke(
            {
                "userid": user_id,
                "language": "zh_CN",
            }
        )

        detail_result = normalize_mcp_result(
            raw_detail_result
        )

        name = find_first_value(
            detail_result,
            {"name"},
        ) or TARGET_NAME

        actual_user_id = find_first_value(
            detail_result,
            {"userid", "userId"},
        ) or user_id

        department_ids = find_department_ids(
            detail_result
        )

        records.append(
            {
                "name": name,
                "user_id": str(actual_user_id),
                "department_ids": department_ids,
            }
        )

        print("\n" + "=" * 50)
        print(f"匹配人员：{index}")
        print(f"姓名：{name}")
        print(f"userId：{actual_user_id}")

        if department_ids:
            print(f"部门 ID：{department_ids}")
        else:
            print("部门 ID：未识别")
            print("用户详情原始返回：")
            print(
                json.dumps(
                    detail_result,
                    ensure_ascii=False,
                    indent=2,
                    default=str,
                )
            )

    print("\n" + "=" * 50)
    print("审批测试程序可用配置：\n")

    for record in records:
        print(f"# {record['name']}")
        print(
            f'ORIGINATOR_USER_ID = "{record["user_id"]}"'
        )

        department_ids = record["department_ids"]

        if len(department_ids) == 1:
            print(
                f"ORIGINATOR_DEPT_ID = {department_ids[0]}"
            )
        elif len(department_ids) > 1:
            print(f"# 可选部门：{department_ids}")
            print(
                "ORIGINATOR_DEPT_ID = 请选择本次审批使用的部门ID"
            )
        else:
            print("ORIGINATOR_DEPT_ID = 未获取到")

        print()


if __name__ == "__main__":
    asyncio.run(main())
