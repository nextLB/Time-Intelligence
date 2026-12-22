"""钉钉审批事件对账。

Stream 订阅可能因连接抖动、断线重连或平台原因漏推 ``bpms_task_change``
的 start 事件。本模块定期或在连接/启动时查询当前待审批列表，与本地已
生成的通知做对比，为缺失的待审批任务补写事件并触发通知。

对账只在确认存在待审批任务时补发通知；查询不完整时也不会误报“没有待办”。
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from typing import Any

from config import (
    DINGTALK_PENDING_DAYS,
    DINGTALK_QUERY_TIMEOUT,
    DINGTALK_RECONCILE_COOLDOWN_SECONDS,
    DINGTALK_RECONCILE_ENABLED,
    DINGTALK_RECONCILE_INTERVAL_SECONDS,
)


logger = logging.getLogger("agent_engine")

# 实际对账运行串行化，避免多个账号/触发点同时扫描模板再次撞上 QPS 限流。
_reconcile_lock = threading.Lock()

_schedule_lock = threading.Lock()
_last_scheduled: dict[tuple[int, str], float] = {}
_inflight: set[tuple[int, str]] = set()

_worker_lock = threading.Lock()
_worker_started = False
_worker_stop = threading.Event()


def _target_enabled(account_id: int, uid: str) -> bool:
    try:
        from ding_talk_class.ding_talk_approval_monitor import get_event_store

        targets = get_event_store().list_targets(
            enabled_only=True,
            account_id=account_id,
        )
    except Exception:
        logger.exception(
            f"读取审批对账目标失败 account_id={account_id} uid={uid}"
        )
        return False

    return any(
        str(item.get("userId") or "") == uid
        for item in targets
    )


def reconcile_account(
    account_id: int,
    uid: str,
    reason: str = "",
) -> dict[str, Any]:
    """对账单个账户的钉钉待审批，补发缺失的 start 通知。"""
    account = int(account_id or 0)
    user_id = str(uid or "").strip()

    if account <= 0 or not user_id:
        return {
            "success": False,
            "skipped": True,
            "reason": "invalid_identity",
        }

    if not _target_enabled(account, user_id):
        return {
            "success": True,
            "skipped": True,
            "reason": "target_not_enabled",
        }

    if not _reconcile_lock.acquire(blocking=False):
        logger.info(
            "审批对账已有任务运行，跳过本次触发 "
            f"account_id={account} uid={user_id} reason={reason}"
        )
        return {
            "success": True,
            "skipped": True,
            "reason": "busy",
        }

    try:
        from ding_talk_class import ding_talk_approval_notifier as notifier
        from ding_talk_class.ding_talk_approval_monitor import get_event_store
        from dingtalk_tools import _get_loop, _prepare_env
        from monitor_class.tasks.approval_provider import ApprovalProvider

        _prepare_env()
        timeout = max(10, int(DINGTALK_QUERY_TIMEOUT))
        provider = ApprovalProvider(
            user_id,
            [],
            DINGTALK_PENDING_DAYS,
            timeout - 2,
            auto_expand=True,
        )
        future = asyncio.run_coroutine_threadsafe(
            provider.run(),
            _get_loop(),
        )

        try:
            approvals, info = future.result(timeout=timeout)
        except Exception as exc:
            future.cancel()
            logger.exception(
                "钉钉审批事件对账查询失败 "
                f"account_id={account} uid={user_id} reason={reason} "
                f"error={exc}"
            )
            return {"success": False, "error": str(exc)}

        found = len(approvals)
        complete = bool(info.get("complete"))
        logger.info(
            "钉钉审批事件对账完成 "
            f"account_id={account} uid={user_id} reason={reason} "
            f"found={found} complete={complete} "
            f"errors={info.get('errors')}"
        )

        eligible_accounts = set(
            notifier.get_notifier().store.accounts_for_staff(user_id)
        )
        if account not in eligible_accounts:
            return {
                "success": True,
                "skipped": True,
                "reason": "account_not_eligible",
                "found": found,
            }

        store = get_event_store()
        considered = 0
        recorded = 0

        for row in approvals:
            if str(row.get("actionerUserId") or "").strip() != user_id:
                continue

            process_instance_id = str(
                row.get("processInstanceId") or ""
            ).strip()
            task_id = str(row.get("taskId") or "").strip()

            if not process_instance_id or not task_id:
                continue

            if notifier.has_notification(
                account,
                user_id,
                process_instance_id,
                task_id,
                "start",
            ):
                continue

            title = str(row.get("title") or "")
            now = time.time()
            event_id = (
                f"reconcile-{process_instance_id}-{task_id}-start"
            )
            record = {
                "event_id": event_id,
                "staff_id": user_id,
                "change_type": "start",
                "change_label": "收到新的待审批",
                "process_instance_id": process_instance_id,
                "task_id": task_id,
                "title": title,
                "is_new_task": True,
                "received_at": now,
            }

            try:
                inserted = store.save_event(
                    event_id=event_id,
                    staff_id=user_id,
                    change_type="start",
                    process_instance_id=process_instance_id,
                    task_id=task_id,
                    title=title,
                    process_code=str(row.get("processCode") or ""),
                    payload={
                        "source": "reconcile",
                        "title": title,
                        "processInstanceId": process_instance_id,
                        "taskId": task_id,
                        "type": "start",
                        "staffId": user_id,
                        "processCode": str(row.get("processCode") or ""),
                    },
                    active_task_count=found,
                    is_new_task=True,
                    received_at=now,
                )
                if inserted:
                    recorded += 1
            except Exception:
                logger.exception(
                    "保存对账补写的审批事件失败 "
                    f"event_id={event_id}"
                )

            notifier.notify_approval_event(record)
            considered += 1
            logger.info(
                "对账补发待审批提醒 event_id=%s account_id=%s uid=%s",
                event_id,
                account,
                user_id,
            )

        return {
            "success": True,
            "found": found,
            "considered": considered,
            "recorded": recorded,
            "complete": complete,
        }
    finally:
        _reconcile_lock.release()


def schedule_reconcile(
    account_id: int,
    uid: str,
    reason: str = "",
    force: bool = False,
) -> bool:
    """在后台线程触发一次单账号对账；受冷却时间和并发保护限制。"""
    if not DINGTALK_RECONCILE_ENABLED:
        return False

    account = int(account_id or 0)
    user_id = str(uid or "").strip()

    if account <= 0 or not user_id:
        return False

    key = (account, user_id)
    now = time.monotonic()

    with _schedule_lock:
        if key in _inflight:
            return False

        last = _last_scheduled.get(key, 0.0)

        if (
            not force
            and now - last < max(0, int(DINGTALK_RECONCILE_COOLDOWN_SECONDS))
        ):
            return False

        _last_scheduled[key] = now
        _inflight.add(key)

    def run() -> None:
        try:
            reconcile_account(account, user_id, reason=reason)
        except Exception:
            logger.exception(
                "审批事件对账后台任务异常 "
                f"account_id={account} uid={user_id} reason={reason}"
            )
        finally:
            with _schedule_lock:
                _inflight.discard(key)

    threading.Thread(
        target=run,
        name=f"approval-reconcile-{account}",
        daemon=True,
    ).start()
    return True


def schedule_reconcile_all(reason: str = "") -> None:
    """为所有已启用监控目标安排一次对账（异步执行，不阻塞调用方）。"""
    if not DINGTALK_RECONCILE_ENABLED:
        return

    def run() -> None:
        try:
            from ding_talk_class.ding_talk_approval_monitor import (
                get_event_store,
            )

            targets = get_event_store().list_targets(enabled_only=True)
        except Exception:
            logger.exception("读取审批监控目标失败，无法触发对账")
            return

        for item in targets:
            account = int(item.get("accountId") or 0)
            uid = str(item.get("userId") or "").strip()

            if account > 0 and uid:
                schedule_reconcile(account, uid, reason=reason)

    threading.Thread(
        target=run,
        name="approval-reconcile-scheduler",
        daemon=True,
    ).start()


def start_reconcile_worker() -> None:
    """启动进程级定期对账线程（幂等）。"""
    if (
        not DINGTALK_RECONCILE_ENABLED
        or int(DINGTALK_RECONCILE_INTERVAL_SECONDS) <= 0
    ):
        return

    global _worker_started

    with _worker_lock:
        if _worker_started:
            return

        _worker_started = True

    interval = max(10, int(DINGTALK_RECONCILE_INTERVAL_SECONDS))

    def loop() -> None:
        logger.info(
            f"钉钉审批事件对账后台线程已启动，间隔 {interval}s"
        )

        while not _worker_stop.wait(interval):
            try:
                schedule_reconcile_all(reason="periodic")
            except Exception:
                logger.exception("钉钉审批事件定期对账循环异常")

    threading.Thread(
        target=loop,
        name="approval-reconcile-worker",
        daemon=True,
    ).start()
