"""工具注册表：集中管理 Agent 可用工具，并提供统一的查询与调用入口。"""

from __future__ import annotations

import logging
from typing import Any

from langchain_core.tools import BaseTool


logger = logging.getLogger("agent_engine")


class ToolRegistry:
    """进程内工具注册表。

    职责：
    1. 注册 LangChain 工具（BaseTool）；
    2. 按名称获取或列出工具（供绑定到模型使用）；
    3. 按名称调用工具，并统一记录与异常处理。
    """

    def __init__(self) -> None:
        self._tools: dict[str, BaseTool] = {}

    def register(
        self,
        tool: BaseTool,
        *,
        override: bool = False,
    ) -> BaseTool:
        """注册单个工具；重名时默认报错，override=True 可覆盖。"""
        name = getattr(tool, "name", "")

        if not name:
            raise ValueError("工具缺少 name，无法注册")

        if name in self._tools and not override:
            raise ValueError(f"工具已存在：{name}")

        self._tools[name] = tool
        logger.info(f"工具已注册：{name}")
        return tool

    def register_many(
        self,
        tools: list[BaseTool],
        *,
        override: bool = False,
    ) -> None:
        """批量注册工具。"""
        for tool in tools:
            self.register(tool, override=override)

    def get(self, name: str) -> BaseTool | None:
        """按名称获取工具，不存在返回 None。"""
        return self._tools.get(name)

    def require(self, name: str) -> BaseTool:
        """按名称获取工具，不存在则抛错。"""
        tool = self._tools.get(name)

        if tool is None:
            raise KeyError(f"未注册的工具：{name}")

        return tool

    def list_tools(self) -> list[BaseTool]:
        """返回全部工具（供绑定到模型 / 生成 schema）。"""
        return list(self._tools.values())

    def names(self) -> list[str]:
        """返回全部工具名称。"""
        return list(self._tools.keys())

    def invoke(
        self,
        name: str,
        arguments: dict[str, Any] | None = None,
    ) -> Any:
        """按名称调用工具，arguments 为工具入参。"""
        tool = self.require(name)

        try:
            result = tool.invoke(arguments or {})
        except Exception:
            logger.exception(
                f"工具调用失败：{name} arguments={arguments}"
            )
            raise

        logger.info(f"工具调用成功：{name} arguments={arguments}")
        return result

    def call(self, name: str, **kwargs: Any) -> Any:
        """按名称调用工具，使用关键字参数传参。"""
        return self.invoke(name, kwargs)

    def __contains__(self, name: object) -> bool:
        return name in self._tools

    def __len__(self) -> int:
        return len(self._tools)
