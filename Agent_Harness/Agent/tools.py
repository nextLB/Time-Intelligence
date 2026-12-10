"""Agent 内置工具集合与默认注册表。"""

from __future__ import annotations

from datetime import datetime

from langchain_core.tools import tool

from config import WEB_SEARCH_ENABLED
from dingtalk_tools import (
    dingtalk_execute_approval_task,
    dingtalk_get_approval_form_schema,
    dingtalk_get_user_detail,
    dingtalk_list_pending_approvals,
    dingtalk_list_user_visible_approval_templates,
    dingtalk_search_user_by_name,
    dingtalk_set_identity,
    dingtalk_submit_test_form_one,
)
from tools_registry import ToolRegistry
from web_tools import fetch_page, web_search


@tool
def get_current_datetime() -> str:
    """查询当前的年月日时分，例如：2026年12月24日 17:30分。"""
    now = datetime.now()

    return (
        f"{now.year}年{now.month:02d}月{now.day:02d}日 "
        f"{now.hour:02d}时{now.minute:02d}分"
    )


@tool
def run_windows_command(
    command: str,
    description: str,
    cwd: str = "",
    timeout_ms: int = 120000,
) -> str:
    """在用户当前 Windows 电脑上执行 PowerShell 命令。

    用于查看磁盘、文件、目录、进程、环境等本机信息。
    该工具由 Harness App 在用户本地执行，引擎侧不直接运行命令。

    调用时必须同时提供 description 参数：
    用一句不懂技术的用户能看懂的中文说明这条命令要做什么、
    会读取或修改什么，不要复述命令本身，不要包含 PowerShell 语法。
    例如：“查看电脑各磁盘的容量和剩余空间”。
    """
    return "client_tool_placeholder"


def create_default_registry() -> ToolRegistry:
    """创建并返回注册了全部内置工具的注册表。"""
    registry = ToolRegistry()
    registry.register(get_current_datetime, executor="local")
    registry.register(run_windows_command, executor="client")

    # 钉钉审批工具：引擎侧调用，写操作由 App 弹窗确认
    registry.register(
        dingtalk_submit_test_form_one,
        executor="local",
    )
    registry.register(
        dingtalk_list_pending_approvals,
        executor="local",
    )
    registry.register(
        dingtalk_execute_approval_task,
        executor="local",
    )
    registry.register(
        dingtalk_set_identity,
        executor="local",
    )
    registry.register(
        dingtalk_search_user_by_name,
        executor="local",
    )
    registry.register(
        dingtalk_get_user_detail,
        executor="local",
    )
    registry.register(
        dingtalk_list_user_visible_approval_templates,
        executor="local",
    )
    registry.register(
        dingtalk_get_approval_form_schema,
        executor="local",
    )

    # 联网工具：引擎侧直连搜索 API，不经过客户端
    if WEB_SEARCH_ENABLED:
        registry.register(web_search, executor="local")
        registry.register(fetch_page, executor="local")

    return registry


_default_registry: ToolRegistry | None = None


def get_default_registry() -> ToolRegistry:
    """获取进程级默认注册表（首次调用时创建）。"""
    global _default_registry

    if _default_registry is None:
        _default_registry = create_default_registry()

    return _default_registry


if __name__ == "__main__":
    registry = get_default_registry()

    print("已注册工具：", registry.names())

    for name in registry.names():
        print(f"  {name}  executor={registry.executor_of(name)}")

    print(
        "当前时间：",
        registry.invoke("get_current_datetime"),
    )
