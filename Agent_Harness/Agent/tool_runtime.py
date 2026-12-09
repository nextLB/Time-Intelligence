"""工具执行上下文。

引擎的工具体注册表是进程级单例，工具函数本身拿不到当前
UserSession。这里用 contextvars 在会话推理线程内暴露当前会话，
供需要与客户端交互的工具（例如执行前弹窗确认）使用。
"""

from contextvars import ContextVar


# 当前正在执行工具的 UserSession；仅在会话推理线程内有效。
current_session: ContextVar = ContextVar(
    "current_session",
    default=None,
)
