"""钉钉审批监控工具（独立模块）。

业务实现全部在 ``ding_talk_approval_monitor.py``，这里只做 LangChain
工具包装、工具展示名注册和向 ToolRegistry 注册。这样现有
``dingtalk_tools.py`` / ``tool_runtime.py`` 不需要为监控功能改动。

依赖 ``dingtalk_stream`` 的模块只在工具真正执行时懒加载，缺少依赖
不会影响引擎启动和其他工具。
"""

from __future__ import annotations

import json
import logging

from langchain_core.tools import tool

from tool_runtime import current_session, TOOL_DISPLAY_NAMES


logger = logging.getLogger("agent_engine")


DISPLAY_NAMES = {
    "dingtalk_start_approval_monitor": "开启钉钉审批监控",
    "dingtalk_list_approval_events": "查询钉钉审批事件",
    "dingtalk_stop_approval_monitor": "停止钉钉审批监控",
}


def _json_result(payload) -> str:
    return json.dumps(payload, ensure_ascii=False)


def _load_monitor_module():
    from ding_talk_class import ding_talk_approval_monitor

    return ding_talk_approval_monitor


def _register_notification_session(session) -> int:
    """登记当前已连接的 UserSession，并补发未读通知汇总。"""
    if session is None or not callable(getattr(session, "send", None)):
        return 0

    try:
        from ding_talk_class import ding_talk_approval_notifier

        return ding_talk_approval_notifier.register_session(session)
    except Exception:
        logger.exception("登记审批通知会话失败")
        return 0


def _notification_status(session) -> dict:
    """返回当前会话的审批通知登记状态，供模型如实汇报。"""
    try:
        from ding_talk_class import ding_talk_approval_notifier

        account_id = int(getattr(session, "account_id", 0) or 0)

        if account_id <= 0:
            return {}

        return {
            "sessionRegistered": bool(
                ding_talk_approval_notifier.is_session_registered(account_id)
            ),
            "unreadCount": int(
                ding_talk_approval_notifier.get_unread_count(account_id)
            ),
        }
    except Exception:
        logger.exception("读取审批通知状态失败")
        return {}


def _session_account_and_user(session, user_id: str) -> tuple[int, str]:
    """从当前会话取 App 账号 ID，并解析实际钉钉 userId。"""
    uid = str(user_id or "").strip()
    account_id = 0

    if session is not None:
        try:
            account_id = int(getattr(session, "account_id", 0) or 0)
        except (TypeError, ValueError):
            account_id = 0

        resolver = getattr(session, "resolve_dingtalk_user_id", None)

        if callable(resolver):
            uid = resolver(uid)

    return account_id, uid


@tool
def dingtalk_start_approval_monitor(
    user_id: str = "",
    user_name: str = "",
) -> str:
    """开始监控对应用户的钉钉审批事件（后台 Stream 监听）。

    当用户说“帮我监控钉钉审批”“开始监听我的待审批”“有新审批提醒我”
    等时调用。只允许监控当前 OAuth 绑定的钉钉账号。当前 App 账号与钉钉 userId 的对应关系会保存到事件库；
    多个 App 账号可以分别登记各自的钉钉账号。

    user_id 留空时使用当前账号保存的钉钉身份；user_name 仅用于日志
    和卡片展示。收到的事件会保存为可查询的资料。

    监控开启且 App 已连接当前账号时，收到新的待审批任务（bpms_task_change
    的 start 事件）会自动向 App 推送气泡实时提醒，不需要模型轮询；
    App 未连接时通知保留未读，下次连接或调用监控工具后汇总为
    “有 N 条新审批”。finish/cancel 事件只写入事件库，不弹窗。
    """
    session = current_session.get()
    account_id, uid = _session_account_and_user(session, user_id)

    if not uid:
        return _json_result({
            "success": False,
            "need_user_id": True,
            "message": (
                "请先在连接设置中登录绑定钉钉。"
            ),
        })

    try:
        monitor = _load_monitor_module()
        result = monitor.start_approval_monitor(
            account_id,
            uid,
            user_name=user_name,
        )
    except Exception as exc:
        logger.exception("启动钉钉审批监控失败")
        return _json_result({
            "success": False,
            "error": f"启动钉钉审批监控失败：{exc}",
        })

    if isinstance(result, dict) and result.get("success"):
        _register_notification_session(session)
        result["notification"] = _notification_status(session)

    return _json_result(result)


@tool
def dingtalk_list_approval_events(
    user_id: str = "",
    limit: int = 10,
    hours: int = 24,
    include_raw: bool = False,
) -> str:
    """查询已保存的钉钉审批事件资料。

    当用户询问“刚才/最近有没有新的审批”“有哪些新的审批提醒”
    “之前的审批记录/审批资料”等时调用。当前 App 账号只能查到它登记
    过的钉钉账号的事件资料；多个 App 账号的数据相互隔离。

    实时提醒由后台自动推送，不需要调用本工具轮询；本工具用于查询
    已保存的事件（含 start/finish/cancel）。

    参数说明：
    - user_id：钉钉 userId；留空时使用当前账号保存的钉钉身份，并查询
      当前绑定的钉钉账号；
    - limit：返回条数，1-100，默认 10；
    - hours：查询最近多少小时的事件，0 表示不限时间；
    - include_raw：是否附带原始事件和完整详情 JSON。

    返回的 item 包含事件字段、完整表单字段（含 componentType/extValue）
    和当前用户的审批任务记录。
    """
    session = current_session.get()
    account_id, uid = _session_account_and_user(session, user_id)

    if not account_id or not uid:
        return _json_result({
            "success": False,
            "need_user_id": True,
            "message": (
                "请先在连接设置中登录绑定钉钉。"
            ),
        })

    try:
        monitor = _load_monitor_module()
        result = monitor.list_approval_events(
            account_id,
            uid,
            limit=limit,
            hours=hours,
            include_raw=include_raw,
        )
    except Exception as exc:
        logger.exception("查询钉钉审批事件失败")
        return _json_result({
            "success": False,
            "error": f"查询钉钉审批事件失败：{exc}",
        })

    if isinstance(result, dict) and result.get("success"):
        _register_notification_session(session)
        result["notification"] = _notification_status(session)

    return _json_result(result)


@tool
def dingtalk_stop_approval_monitor(user_id: str = "") -> str:
    """停止当前 App 账号某个钉钉账号的后续审批事件采集。

    只停止后续采集，已保存的历史资料仍然保留在事件库中，之后再次调用
    dingtalk_start_approval_monitor 可以重新开启。停止后该钉钉账号的
    新待审批也不再实时推送。由于钉钉 Stream SDK 没有停止接口，后台连接
    会保持到引擎进程结束，但这段时间该钉钉账号的事件会被忽略。
    """
    session = current_session.get()
    account_id, uid = _session_account_and_user(session, user_id)

    if not uid:
        return _json_result({
            "success": False,
            "need_user_id": True,
            "message": "user_id 不能为空，请先确定要停止监控的钉钉 userId。",
        })

    try:
        monitor = _load_monitor_module()
        result = monitor.stop_approval_monitor(account_id, uid)
    except Exception as exc:
        logger.exception("停止钉钉审批监控失败")
        return _json_result({
            "success": False,
            "error": f"停止钉钉审批监控失败：{exc}",
        })

    if isinstance(result, dict) and result.get("success"):
        _register_notification_session(session)
        result["notification"] = _notification_status(session)

    return _json_result(result)


def register_approval_monitor_tools(registry) -> None:
    """向引擎 ToolRegistry 注册监控工具，并补充展示名。"""
    for name, display_name in DISPLAY_NAMES.items():
        TOOL_DISPLAY_NAMES.setdefault(name, display_name)

    for tool_object in (
        dingtalk_start_approval_monitor,
        dingtalk_list_approval_events,
        dingtalk_stop_approval_monitor,
    ):
        if tool_object.name not in registry.names():
            registry.register(tool_object, executor="local")
