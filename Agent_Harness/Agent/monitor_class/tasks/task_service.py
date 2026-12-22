"""统一待办入口。身份来自当前会话，分页快照仅供原会话短期使用。"""

import json
import asyncio
import logging
import secrets
import threading
import time
from collections import Counter

from langchain_core.tools import tool
from tool_runtime import current_session, emit_tool_progress
from ding_talk_class.dingtalk_oauth import get_bound_identity
from .approval_provider import ApprovalProvider
from .work_order_provider import list_orders

logger = logging.getLogger("agent_engine")
_page_lock = threading.Lock()


# 从存活会话取得本地账号 ID 和绑定的钉钉 userId，未绑定时后者为空。
# 会话无效或会话内两处账号不一致时抛出 PermissionError，调用方不得回退到默认账号。
def identity(session):
    if session is None or not session.is_alive():
        raise PermissionError("请先登录并连接当前账号")
    aid = int(session.account_id)
    if aid <= 0 or int(session.account.get("account_id") or 0) != aid:
        raise PermissionError("当前登录账号无效")
    # 工单按本地账号筛选，审批按其绑定的钉钉账号筛选。未绑定时仍可单独查询本地工单。
    binding = get_bound_identity(aid) or {}
    return aid, str(binding.get("dingtalk_user_id") or "").strip()


# 把同步工具调用转交给钉钉事件循环，返回审批明细和覆盖情况。
# 内部超时比外层等待少两秒，让查询有机会先整理已获取的结果和失败原因。
def collect_approvals(uid, codes, days, auto_expand):
    import dingtalk_tools as dt

    if not uid:
        return [], dict(
            success=False, complete=False, errors={"请先在连接设置中登录绑定钉钉": 1}
        )
    if not dt.DINGTALK_CLIENT_ID or not dt.DINGTALK_CLIENT_SECRET:
        return [], dict(success=False, complete=False, errors={"钉钉应用尚未配置": 1})
    dt._prepare_env()
    emit_tool_progress(
        "正在核对本人待审批总数并查询审批模板…" if not codes else "正在查询指定模板…"
    )
    timeout = max(5, dt.DINGTALK_QUERY_TIMEOUT)
    provider = ApprovalProvider(uid, codes, days, timeout - 2, auto_expand=auto_expand)
    future = asyncio.run_coroutine_threadsafe(provider.run(), dt._get_loop())
    try:
        return future.result(timeout=timeout)
    except Exception as exc:
        future.cancel()
        logger.warning(
            f"钉钉待审批查询中断 user_id={uid} timeout={timeout}s "
            f"error={exc}"
        )
        return [], dict(success=False, complete=False, errors={"审批查询中断": 1})


# 首屏查询先汇总全部已查明细和分类统计，再由 query 切页。
# legacy 表示兼容原审批工具的返回结构，综合待办无需携带审批表单内容。
def _query(aid, uid, source, status, codes, days, legacy):
    from config import DINGTALK_PENDING_DAYS

    rows, coverage = [], {}
    if source != "approval":
        try:
            orders = list_orders(aid, status)
            rows.extend(orders)
            coverage["work_order"] = dict(
                success=True, complete=True, found=len(orders)
            )
        except Exception:
            coverage["work_order"] = dict(
                success=False, complete=False, errors={"工单读取失败": 1}
            )
    if source != "work_order" and status != "following":
        try:
            approvals, info = collect_approvals(
                uid, codes, days or DINGTALK_PENDING_DAYS, not days
            )
            if any(not uid or row["actionerUserId"] != uid for row in approvals):
                raise PermissionError("审批身份不一致")
            if not legacy:
                for row in approvals:
                    row.pop("formComponentValues", None)
            rows.extend(approvals)
            coverage["approval"] = info
        except Exception:
            coverage["approval"] = dict(
                success=False, complete=False, errors={"审批查询失败": 1}
            )
    # 各来源内部保持原有顺序，按任务类别汇总，跟进事项单独计数。
    rows.sort(
        key=lambda r: {"待审批": 0, "待接收": 1, "待完成": 2, "待验收": 3, "跟进中": 4}[
            r["category"]
        ]
    )
    # 某个来源失败时保留其他来源的结果，用 complete 标明是否查全，避免把查询失败当作零条。
    complete = all(v["complete"] for v in coverage.values())
    success = any(v["success"] for v in coverage.values())
    counts = Counter(r["category"] for r in rows)
    message = (
        ("查询范围内共" if complete else "结果不完整，当前查到")
        + str(len(rows))
        + " 条"
    )
    if not complete:
        message += "，请说明未覆盖范围，不能据此断言没有其他任务"
    result = dict(
        success=success,
        complete=complete,
        partial=not complete,
        coverage=coverage,
        count=len(rows),
        total=len(rows),
        summary=dict(counts),
        message=message,
        actionableCount=len(rows) - counts["跟进中"],
    )
    if legacy:
        result["scope"] = dict(
            userId=uid,
            processCodes=codes,
            days=coverage["approval"].get("days", days),
            allTemplates=not codes,
        )
    if not success:
        result["error"] = "；".join(
            k for v in coverage.values() for k in v.get("errors", {})
        )
    return rows, result


# 统一入口返回 JSON 字符串。user_id 只用于校验，不能指定另一个查询对象。
# days 为零时采用配置的初始天数，指定天数或模板时尊重调用方限定的范围。
def query(
    source="all",
    status="pending",
    limit=20,
    cursor="",
    user_id="",
    codes=None,
    days=0,
    legacy=False,
):
    """每次调用及返回前核验登录状态与绑定。游标不包含账号或任务数据。"""
    session = current_session.get()
    try:
        owner = identity(session)
        aid, uid = owner
        if user_id.strip() and user_id.strip() != uid:
            raise PermissionError("只能查询当前登录绑定的钉钉账号")
        if legacy and not uid:
            return json.dumps(
                dict(success=False, need_dingtalk_login=True, error="请先登录绑定钉钉"),
                ensure_ascii=False,
            )
        if source not in ("all", "work_order", "approval") or status not in (
            "all",
            "pending",
            "following",
        ):
            raise ValueError("任务来源或状态无效")
        if source == "approval" and status == "following":
            raise ValueError("跟进中仅适用于工单")
        if not 1 <= limit <= 100:
            raise ValueError("每页数量应为 1 到 100")
        if not 0 <= days <= 120:
            raise ValueError("查询天数应为 1 到 120")
        codes = list(dict.fromkeys(c.strip() for c in (codes or []) if c.strip()))
        # 每个会话只保留一份分页快照。新查询会替换旧快照，翻页不延长首次查询的有效期。
        # 锁只保护快照读写，避免钉钉网络请求阻塞其他会话取页。
        if cursor:
            with _page_lock:
                page = getattr(session, "_my_task_page", None)
            if (
                not page
                or page[0] != cursor
                or page[1] != owner
                or page[2] != legacy
                or time.monotonic() > page[3]
            ):
                raise PermissionError("翻页凭据无效或已过期，请重新查询")
            _, _, _, expires, rows, meta, offset, previous = page
            # 续页沿用首次查询的范围和页大小，保证游标偏移量对应同一份结果。
            source, status, codes, days, limit = previous
        else:
            rows, meta = _query(aid, uid, source, status, codes, days, legacy)
            offset = 0
            expires = time.monotonic() + 120
        if cursor or source == "all":
            # 等待远程查询期间或翻页前若工单发生变化，拒绝返回旧快照。
            if (
                "work_order" in meta["coverage"]
                and meta["coverage"]["work_order"]["success"]
            ):
                current = list_orders(aid, status)
                cached = [r for r in rows if r["source"] == "work_order"]
                if sorted(current, key=lambda x: x["workOrderId"]) != sorted(
                    cached, key=lambda x: x["workOrderId"]
                ):
                    raise PermissionError("工单发生变化，请重新查询")
        # 远程查询期间可能退出登录或重新绑定钉钉，返回数据前再次核对两种身份。
        if current_session.get() is not session or identity(session) != owner:
            raise PermissionError("查询期间账号或绑定发生变化，请重新查询")
        # 仅明细按页截取，count 和 summary 仍统计整个已查结果，不能跨页累加。
        items = rows[offset : offset + limit]
        end = offset + len(items)
        token = secrets.token_urlsafe(18) if end < len(rows) else ""
        with _page_lock:
            session._my_task_page = (
                (
                    token,
                    owner,
                    legacy,
                    expires,
                    rows,
                    meta,
                    end,
                    (source, status, codes, days, limit),
                )
                if token
                else None
            )
        emit_tool_progress(meta["message"])
        return json.dumps(
            dict(
                meta,
                items=items,
                returned=len(items),
                has_more=bool(token),
                truncated=bool(token),
                next_cursor=token,
            ),
            ensure_ascii=False,
        )
    except (PermissionError, ValueError) as exc:
        return json.dumps(dict(success=False, error=str(exc)), ensure_ascii=False)
    except Exception:
        return json.dumps(
            dict(success=False, error="任务查询异常，请重新登录后重试"),
            ensure_ascii=False,
        )


@tool
def list_my_tasks(
    source: str = "all", status: str = "pending", limit: int = 20, cursor: str = ""
) -> str:
    """查询当前登录者要处理的任务。泛问有什么事要做时优先使用，不能传其他人的身份。
    source 默认 all 汇总钉钉 OA 审批与本地工单，也可选 approval 或 work_order。
    status 默认 pending 仅本人待处理，following 仅我创建且别人处理的跟进工单，all 包含两者。
    不含普通钉钉待办和日程。limit 为每页 1 到 100 条，续页传上次 next_cursor。
    complete 为 false 必须说明缺失范围，结果总数和本人待处理数分别见 total、actionableCount。
    """
    return query(source, status, limit, cursor)
