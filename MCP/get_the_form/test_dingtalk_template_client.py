import argparse
import asyncio
import json
import os
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

from langchain_mcp_adapters.client import MultiServerMCPClient


# ==================== 配置区 ====================

DINGTALK_CLIENT_ID = "dingwhe0uqdkqbozi33g"
DINGTALK_CLIENT_SECRET = "Jb62fhFXPku0BHzj7e6s_U5oN7dSQfqcPULtq8i-2awi5NVzedjlZVSDB4U_yq6O"

TARGET_USER_ID = "025861424151672834"
TARGET_USER_NAME = "刘博"

MAX_RESULTS = 100

MCP_SERVER_PATH = str(
    Path(__file__).resolve().with_name("dingtalk_template_mcp.py")
)

DEFAULT_OUTPUT_DIR = str(
    Path(__file__).resolve().with_name("form_schema_output")
)


# ==================== 辅助函数 ====================

def configure_console_utf8() -> None:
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
    for tool in tools:
        if tool.name == name:
            return tool

    raise RuntimeError(
        f"未找到工具：{name}\n"
        f"当前工具：{[tool.name for tool in tools]}"
    )


def print_permission_hint(error: str) -> None:
    text = error.lower()
    if any(
        keyword in text
        for keyword in (
            "forbidden",
            "permission",
            "auth",
            "403",
            "401",
            "nopermission",
            "工作流模板读权限",
        )
    ):
        print("\n可能缺少接口权限：")
        print("  钉钉开放平台 -> 你的企业内部应用 -> 权限管理")
        print("  申请开通：工作流模板读权限（Workflow.Form.Read）")
        print("  开通后需要重新发布应用版本，并等待权限生效。")


def print_template(index: int, item: dict[str, Any]) -> None:
    print("-" * 88)
    print(f"[{index}] {item.get('name') or '未命名审批模板'}")
    print(f"processCode：{item.get('processCode') or '未返回'}")
    print(f"分组：{item.get('dirName') or '无'}（{item.get('dirId') or '无'}）")
    print(f"表单地址：{item.get('url') or '无'}")
    print(f"图标地址：{item.get('iconUrl') or '无'}")


async def query_templates(
    list_tool: Any,
    user_id: str,
) -> dict[str, Any]:
    result = parse_tool_result(
        await list_tool.ainvoke(
            {
                "user_id": user_id,
                "max_results": MAX_RESULTS,
                "next_token": 0,
            }
        )
    )

    if not result.get("success"):
        error = str(result.get("error") or result)
        print_permission_hint(error)
        raise RuntimeError(f"查询审批模板失败：\n{error}")

    return result


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="查询钉钉用户可见审批表单，并批量导出表单 schema。"
    )
    parser.add_argument(
        "user_id",
        nargs="?",
        default=None,
        help="要查询的钉钉 userId；传 all 表示查询企业全部。默认使用 TARGET_USER_ID。",
    )
    parser.add_argument(
        "--all",
        action="store_true",
        help="查询企业全部审批表单。",
    )
    parser.add_argument(
        "--out",
        default=DEFAULT_OUTPUT_DIR,
        help=f"导出目录，默认：{DEFAULT_OUTPUT_DIR}",
    )
    parser.add_argument(
        "--format",
        choices=("json", "md", "both"),
        default="both",
        help="导出格式，默认 both。",
    )
    parser.add_argument(
        "--no-schema",
        action="store_true",
        help="只列出表单，不拉取每个表单的 schema。",
    )
    return parser.parse_args()


async def collect_form_schemas(
    schema_tool: Any,
    items: list[dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    schemas: dict[str, dict[str, Any]] = {}
    total = len(items)

    for index, item in enumerate(items, start=1):
        process_code = str(item.get("processCode") or "").strip()
        name = item.get("name") or "未命名表单"

        if not process_code:
            continue

        print(
            f"[{index}/{total}] 拉取表单 schema："
            f"{name}（{process_code}）..."
        )

        try:
            schema = parse_tool_result(
                await schema_tool.ainvoke(
                    {
                        "process_code": process_code,
                        "include_raw": True,
                    }
                )
            )
        except Exception as exc:
            error = str(exc)
            schemas[process_code] = {"success": False, "error": error}
            print(f"    异常：{error}")
            print_permission_hint(error)
            continue

        if schema.get("success"):
            schemas[process_code] = schema
            print("    成功")
        else:
            error = str(schema.get("error") or schema)
            schemas[process_code] = {"success": False, "error": error}
            print(f"    失败：{error}")
            print_permission_hint(error)

    return schemas


def md_cell(value: Any) -> str:
    text = "" if value is None else str(value)
    return (
        text.replace("|", "\\|")
        .replace("\r", " ")
        .replace("\n", " ")
        .strip()
    )


def flatten_controls(
    controls: list[dict[str, Any]],
    prefix: str = "",
) -> list[tuple[dict[str, Any], str]]:
    rows: list[tuple[dict[str, Any], str]] = []

    for control in controls or []:
        label = control.get("label") or control.get("text") or ""
        full_label = (
            f"{prefix} / {label}"
            if prefix and label
            else (label or prefix)
        )
        rows.append((control, full_label))

        children = control.get("children") or []
        if children:
            rows.extend(flatten_controls(children, prefix=full_label or prefix))

    return rows


def build_markdown(payload: dict[str, Any]) -> str:
    lines: list[str] = []
    user = payload.get("user") or {}

    lines.append("# 钉钉审批表单样式汇总")
    lines.append("")
    lines.append(f"- 生成时间：{payload.get('generatedAt') or ''}")
    lines.append(
        f"- 用户：{user.get('label') or '未知'}"
        f"（userId: {user.get('userId') or '企业全部'}）"
    )
    lines.append(f"- 表单总数：{payload.get('templateCount') or 0}")
    lines.append(f"- schema 成功：{payload.get('schemaSuccessCount') or 0}")
    lines.append(f"- schema 失败：{payload.get('schemaFailureCount') or 0}")
    lines.append("")

    for index, entry in enumerate(payload.get("templates") or [], start=1):
        name = entry.get("name") or "未命名表单"
        lines.append(f"## {index}. {name}")
        lines.append("")
        lines.append(f"- processCode：`{entry.get('processCode') or '无'}`")

        if entry.get("dirName") or entry.get("dirId"):
            lines.append(
                f"- 分组：{entry.get('dirName') or '无'}"
                f"（{entry.get('dirId') or '无'}）"
            )
        if entry.get("url"):
            lines.append(f"- 表单地址：{entry.get('url')}")

        schema = entry.get("schema")
        if not schema:
            lines.append(
                f"- schema：获取失败，{entry.get('schemaError') or '未知错误'}"
            )
            lines.append("")
            continue

        if schema.get("status"):
            lines.append(f"- 状态：{schema.get('status')}")
        if schema.get("memo"):
            lines.append(f"- 表单说明：{schema.get('memo')}")
        if schema.get("creatorUserId"):
            lines.append(f"- 创建人：{schema.get('creatorUserId')}")
        lines.append(f"- 顶层控件数量：{schema.get('controlCount') or 0}")

        rows = flatten_controls(schema.get("controls") or [])
        lines.append(f"- 展开后字段数：{len(rows)}")
        lines.append("")

        if rows:
            lines.append("| # | 字段名 | 控件类型 | 必填 | 选项/说明 |")
            lines.append("|---|---|---|---|---|")
            for row_index, (control, label) in enumerate(rows, start=1):
                details: list[str] = []
                if control.get("options"):
                    options = " / ".join(
                        str(option) for option in control["options"]
                    )
                    details.append(f"选项：{options}")
                if control.get("placeholder"):
                    details.append(f"提示：{control['placeholder']}")
                if control.get("unit"):
                    details.append(f"单位：{control['unit']}")
                if control.get("format"):
                    details.append(f"格式：{control['format']}")
                if control.get("text"):
                    details.append(f"说明：{control['text']}")
                if control.get("align"):
                    details.append(f"对齐：{control['align']}")
                if control.get("tableViewMode"):
                    details.append(f"明细模式：{control['tableViewMode']}")

                lines.append(
                    "| "
                    + " | ".join(
                        [
                            str(row_index),
                            md_cell(label),
                            md_cell(control.get("componentName")),
                            "是" if control.get("required") else "否",
                            md_cell("；".join(details)),
                        ]
                    )
                    + " |"
                )
        else:
            lines.append("_该表单未返回控件。_")

        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def save_schema_outputs(
    output_dir: str,
    output_format: str,
    user_id: str,
    user_label: str,
    items: list[dict[str, Any]],
    schemas: dict[str, dict[str, Any]],
) -> list[Path]:
    target_dir = Path(output_dir).expanduser()
    target_dir.mkdir(parents=True, exist_ok=True)

    generated_at = datetime.now().isoformat(timespec="seconds")
    success_count = sum(
        1 for schema in schemas.values() if schema.get("success")
    )

    payload: dict[str, Any] = {
        "generatedAt": generated_at,
        "user": {
            "userId": user_id or None,
            "label": user_label,
        },
        "templateCount": len(items),
        "schemaSuccessCount": success_count,
        "schemaFailureCount": len(items) - success_count,
        "templates": [],
    }

    for item in items:
        process_code = str(item.get("processCode") or "").strip()
        schema = schemas.get(process_code)
        entry = dict(item)

        if schema and schema.get("success"):
            entry["schema"] = schema
        else:
            entry["schema"] = None
            entry["schemaError"] = (
                (schema or {}).get("error") or "未获取 schema"
            )

        payload["templates"].append(entry)

    saved: list[Path] = []

    if output_format in ("json", "both"):
        json_path = target_dir / "approval_forms.json"
        with json_path.open("w", encoding="utf-8") as file:
            json.dump(payload, file, ensure_ascii=False, indent=2)
        saved.append(json_path)

    if output_format in ("md", "both"):
        md_path = target_dir / "approval_forms.md"
        md_path.write_text(build_markdown(payload), encoding="utf-8")
        saved.append(md_path)

    return saved


# ==================== 主程序 ====================

async def main() -> None:
    configure_console_utf8()
    args = parse_args()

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
        "dingtalk_template": {
            "command": sys.executable,
            "args": [MCP_SERVER_PATH],
            "transport": "stdio",
            "env": env,
        }
    }

    print("=" * 88)
    print("钉钉审批表单自动发现 MCP Demo")
    print("=" * 88)
    print("\n正在启动钉钉审批模板 MCP Server...")

    client = MultiServerMCPClient(mcp_config)
    tools = await client.get_tools()

    print("\n已加载 MCP 工具：")
    for tool in tools:
        print(f"- {tool.name}")

    list_tool = find_tool(
        tools,
        "dingtalk_list_user_visible_approval_templates",
    )

    schema_tool: Any | None = None
    if not args.no_schema:
        schema_tool = find_tool(
            tools,
            "dingtalk_get_approval_form_schema",
        )

    target_user_id = TARGET_USER_ID
    if args.all:
        target_user_id = ""
    elif args.user_id is not None:
        argument = args.user_id.strip()
        target_user_id = "" if argument.lower() in ("all", "--all") else argument

    if target_user_id == TARGET_USER_ID:
        target_label = TARGET_USER_NAME or target_user_id
    elif target_user_id:
        target_label = target_user_id
    else:
        target_label = "企业全部"

    print(
        f"\n正在查询 {target_label} "
        f"（userId: {target_user_id or '企业全部'}）可见的审批表单..."
    )

    result = await query_templates(list_tool, target_user_id)
    items = result.get("items") or []

    print("\n" + "=" * 88)
    print("查询完成")
    print(f"用户：{target_label}")
    print(f"userId：{result.get('userId') or '企业全部'}")
    print(f"分页次数：{result.get('pageCount')}")
    print(f"模板总数：{result.get('count')}")
    print("=" * 88)

    if not items:
        print("\n该用户当前没有查询到可见的审批模板。")
        return

    print()
    for index, item in enumerate(items, start=1):
        print_template(index, item)

    print("-" * 88)

    print("\n模板数据 JSON：")
    print(json.dumps(items, ensure_ascii=False, indent=2))

    process_codes = [
        item["processCode"]
        for item in items
        if item.get("processCode")
    ]
    print("\n可直接用于待审批查询的 PROCESS_CODES：")
    print(json.dumps(process_codes, ensure_ascii=False, indent=2))

    schemas: dict[str, dict[str, Any]] = {}
    if args.no_schema:
        print("\n已跳过表单 schema 拉取（--no-schema）。")
    else:
        print("\n开始批量拉取表单 schema...")
        schemas = await collect_form_schemas(schema_tool, items)
        print("\n批量拉取完成。")

    saved_files = save_schema_outputs(
        output_dir=args.out,
        output_format=args.format,
        user_id=result.get("userId") or target_user_id,
        user_label=target_label,
        items=items,
        schemas=schemas,
    )

    print("\n已导出文件：" if saved_files else "\n没有导出文件。")
    for path in saved_files:
        print(f"- {path}")


if __name__ == "__main__":
    asyncio.run(main())
