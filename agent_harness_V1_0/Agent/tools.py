"""Agent 内置工具集合与默认注册表。"""

from __future__ import annotations

from datetime import datetime

from langchain_core.tools import tool

from tools_registry import ToolRegistry


@tool
def get_current_datetime() -> str:
    """查询当前的年月日时分，例如：2026年12月02日 17时30分。"""
    now = datetime.now()

    return (
        f"{now.year}年{now.month:02d}月{now.day:02d}日 "
        f"{now.hour:02d}时{now.minute:02d}分"
    )


def create_default_registry() -> ToolRegistry:
    """创建并返回注册了全部内置工具的注册表。"""
    registry = ToolRegistry()
    registry.register(get_current_datetime)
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
    print("当前时间：", registry.invoke("get_current_datetime"))
