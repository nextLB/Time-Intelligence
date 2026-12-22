"""钉钉审批待办通知：把监控事件推送到 HarnessApp 的非模态气泡。

设计边界（当前阶段，不改 engine.py）：

- 监控服务每收到一条新的审批任务事件，就为所有启用了该钉钉账号的
  App 账号各生成一条通知记录；
- 如果当前进程里已经通过监控工具登记了对应账号的 UserSession，就
  立即通过 ``session.send()`` 推送 ``approval_notification``；
- 推送失败的或者当时没有在线会话的通知保留为未读；
- 下一次在 App 对话中调用任一审批监控工具时，重新登记当前
  UserSession，并把所有未读通知汇总成一条
  ``approval_notification_summary``（文案固定为“有 N 条新审批”）；
- 通知已读状态按 ``delivered_at`` 记录，发送成功后不会再重复弹出。

由于当前阶段不修改引擎连接生命周期，只有通过监控工具登记过的
UserSession 才能收到推送；App 只登录、未连接模型或引擎重启后尚未
重新调用监控工具时，未读通知会保留在本地数据库中等待下次登记。

C++ 侧需要处理的两类 TCP JSONL 事件：

``approval_notification``
    type / account_id / user_id / event_id / change_type /
    change_label / title / process_instance_id / task_id /
    is_new_task / received_at / received_at_text / text

``approval_notification_summary``
    type / account_id / user_id / count / text

其中 ``text`` 已经是可以直接显示的中文文案；summary 的文案固定为
“有 N 条新审批”。
"""

from __future__ import annotations

import logging
import sqlite3
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any


logger = logging.getLogger("agent_engine")

# 只对“新的待审批任务”弹窗提醒；finish/cancel 仍写入事件库供查询，但不推送通知。
# 若产品需要 finish/cancel 也提醒，只需调整这个集合。
NOTIFY_CHANGE_TYPES = ("start",)


def should_notify_change(
    change_type: str,
    is_new_task: bool | None = None,
) -> bool:
    """判断某个审批事件变化类型是否需要弹出待审批提醒。"""
    return str(change_type or "").strip() in NOTIFY_CHANGE_TYPES


def _change_label(change_type: str, is_new_task: bool | None = None) -> str:
    """与监控模块一致的中文事件名称；通知记录里通常已带有 change_label。"""
    if change_type == "start":
        if is_new_task is False:
            return "待审批任务发生更新"
        return "收到新的待审批"

    if change_type == "finish":
        return "已处理或转交"

    if change_type == "cancel":
        return "待审批已取消"

    return f"状态变化（{change_type or '未知'}）"


def _format_received_at(timestamp: Any) -> str:
    try:
        return datetime.fromtimestamp(float(timestamp)).strftime(
            "%Y-%m-%d %H:%M:%S"
        )
    except (TypeError, ValueError, OSError, OverflowError):
        return ""


def _session_account_id(session: Any) -> int:
    try:
        return int(getattr(session, "account_id", 0) or 0)
    except (TypeError, ValueError):
        return 0


def _session_can_send(session: Any) -> bool:
    if session is None or not callable(getattr(session, "send", None)):
        return False

    is_alive = getattr(session, "is_alive", None)

    if callable(is_alive):
        try:
            return bool(is_alive())
        except Exception:
            return False

    return bool(getattr(session, "alive", True))


def build_approval_notification_event(
    record: dict[str, Any],
    account_id: int,
    session: Any = None,
) -> dict[str, Any]:
    """构造实时推送给 App 的一条审批通知事件。"""
    change_type = str(record.get("change_type") or "")
    is_new_task = record.get("is_new_task")
    change_label = str(record.get("change_label") or "").strip()

    if not change_label:
        change_label = _change_label(change_type, is_new_task)

    received_at = float(record.get("received_at") or time.time())
    title = str(record.get("title") or "").strip() or "钉钉审批待办"

    event: dict[str, Any] = {
        "type": "approval_notification",
        "account_id": int(account_id),
        "event_id": str(record.get("event_id") or ""),
        "change_type": change_type,
        "change_label": change_label,
        "title": title,
        "process_instance_id": str(
            record.get("process_instance_id") or ""
        ),
        "task_id": str(record.get("task_id") or ""),
        "is_new_task": is_new_task,
        "received_at": received_at,
        "received_at_text": _format_received_at(received_at),
        "text": f"{change_label}：{title}",
    }

    user_id = getattr(session, "user_id", None)

    if isinstance(user_id, int) and user_id > 0:
        event["user_id"] = user_id

    return event


def build_approval_summary_event(
    account_id: int,
    count: int,
    session: Any = None,
) -> dict[str, Any]:
    """构造离线未读通知汇总事件。"""
    event: dict[str, Any] = {
        "type": "approval_notification_summary",
        "account_id": int(account_id),
        "count": int(count),
        "text": f"有 {int(count)} 条新审批",
    }

    user_id = getattr(session, "user_id", None)

    if isinstance(user_id, int) and user_id > 0:
        event["user_id"] = user_id

    return event


class ApprovalNotificationStore:
    """审批通知的未读/已送达状态存储（与监控事件共用 SQLite 文件）。"""

    def __init__(self, db_path: Path | str | None = None):
        if db_path is None:
            # 延后导入：避免在缺少 dingtalk_stream 时阻止引擎启动，
            # 也避免和监控模块形成顶层循环导入。
            from ding_talk_class.ding_talk_approval_monitor import (
                get_event_store,
            )

            db_path = get_event_store().db_path

        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)

        self._lock = threading.RLock()
        self._conn = sqlite3.connect(
            str(self.db_path),
            check_same_thread=False,
            timeout=10,
        )
        self._conn.row_factory = sqlite3.Row

        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS approval_notifications (
                    account_id INTEGER NOT NULL,
                    event_id TEXT NOT NULL,
                    staff_id TEXT NOT NULL DEFAULT '',
                    change_type TEXT NOT NULL DEFAULT '',
                    change_label TEXT NOT NULL DEFAULT '',
                    title TEXT NOT NULL DEFAULT '',
                    process_instance_id TEXT NOT NULL DEFAULT '',
                    task_id TEXT NOT NULL DEFAULT '',
                    is_new_task INTEGER,
                    received_at REAL NOT NULL,
                    created_at REAL NOT NULL,
                    delivered_at REAL,
                    PRIMARY KEY (account_id, event_id)
                )
                """
            )
            self._conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_approval_notifications_unread
                ON approval_notifications (account_id, delivered_at, received_at)
                """
            )
            self._conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_approval_notifications_task
                ON approval_notifications (
                    account_id, staff_id, process_instance_id, task_id, change_type
                )
                """
            )
            self._conn.commit()

    def accounts_for_staff(self, staff_id: str) -> list[int]:
        """返回启用了该钉钉 userId 监控的全部 App 账号。"""
        uid = str(staff_id or "").strip()

        if not uid:
            return []

        with self._lock:
            try:
                rows = self._conn.execute(
                    """
                    SELECT DISTINCT account_id
                    FROM approval_monitor_targets
                    WHERE dingtalk_user_id = ?
                      AND enabled = 1
                      AND account_id > 0
                    ORDER BY account_id
                    """,
                    (uid,),
                ).fetchall()
            except sqlite3.Error:
                logger.exception("查询审批通知接收账号失败")
                return []

        from ding_talk_class.dingtalk_oauth import list_bound_identities
        bindings = list_bound_identities()
        return [int(row["account_id"]) for row in rows
                if bindings.get(row["account_id"], {}).get("dingtalk_user_id") == uid]

    def has_notification(
        self,
        account_id: int,
        staff_id: str,
        process_instance_id: str,
        task_id: str,
        change_type: str = "start",
    ) -> bool:
        """按任务维度判断是否已为该账号生成过通知（含已送达）。"""
        if not (
            str(staff_id or "").strip()
            and str(process_instance_id or "").strip()
            and str(task_id or "").strip()
        ):
            return False

        with self._lock:
            row = self._conn.execute(
                """
                SELECT 1 FROM approval_notifications
                WHERE account_id = ?
                  AND staff_id = ?
                  AND process_instance_id = ?
                  AND task_id = ?
                  AND change_type = ?
                LIMIT 1
                """,
                (
                    int(account_id),
                    str(staff_id).strip(),
                    str(process_instance_id).strip(),
                    str(task_id).strip(),
                    str(change_type or "start"),
                ),
            ).fetchone()

        return row is not None

    def add_notification(
        self,
        account_id: int,
        record: dict[str, Any],
    ) -> bool:
        """写入一条未读通知；同一账号的同一 event_id 或同一任务只写一次。"""
        event_id = str(record.get("event_id") or "").strip()

        if not event_id:
            return False

        now = time.time()
        received_at = float(record.get("received_at") or now)
        is_new_task = record.get("is_new_task")
        change_type = str(record.get("change_type") or "")
        change_label = str(record.get("change_label") or "").strip()
        staff_id = str(record.get("staff_id") or "")
        process_instance_id = str(record.get("process_instance_id") or "")
        task_id = str(record.get("task_id") or "")

        if not change_label:
            change_label = _change_label(change_type, is_new_task)

        with self._lock:
            try:
                # 同一任务可能同时来自 Stream 事件和对账合成事件，按任务维度幂等去重。
                if change_type and process_instance_id and task_id:
                    duplicate = self._conn.execute(
                        """
                        SELECT 1 FROM approval_notifications
                        WHERE account_id = ?
                          AND staff_id = ?
                          AND process_instance_id = ?
                          AND task_id = ?
                          AND change_type = ?
                        LIMIT 1
                        """,
                        (
                            int(account_id),
                            staff_id,
                            process_instance_id,
                            task_id,
                            change_type,
                        ),
                    ).fetchone()
                    if duplicate is not None:
                        return False

                cursor = self._conn.execute(
                    """
                    INSERT OR IGNORE INTO approval_notifications (
                        account_id, event_id, staff_id, change_type,
                        change_label, title, process_instance_id, task_id,
                        is_new_task, received_at, created_at, delivered_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)
                    """,
                    (
                        int(account_id),
                        event_id,
                        staff_id,
                        change_type,
                        change_label,
                        str(record.get("title") or ""),
                        process_instance_id,
                        task_id,
                        (
                            None
                            if is_new_task is None
                            else int(bool(is_new_task))
                        ),
                        received_at,
                        now,
                    ),
                )
                self._conn.commit()
                return cursor.rowcount > 0
            except sqlite3.Error:
                try:
                    self._conn.rollback()
                except sqlite3.Error:
                    pass
                raise

    @staticmethod
    def _notify_placeholders() -> str:
        return ",".join("?" for _ in NOTIFY_CHANGE_TYPES)

    def unread_for_account(self, account_id: int) -> list[dict[str, Any]]:
        from ding_talk_class.dingtalk_oauth import get_bound_identity
        uid = (get_bound_identity(account_id) or {}).get("dingtalk_user_id")
        if not uid:
            return []
        placeholders = self._notify_placeholders()
        with self._lock:
            rows = self._conn.execute(
                f"""
                SELECT * FROM approval_notifications
                WHERE account_id = ? AND staff_id = ? AND delivered_at IS NULL
                  AND change_type IN ({placeholders})
                ORDER BY received_at, rowid
                """,
                (int(account_id), uid, *NOTIFY_CHANGE_TYPES),
            ).fetchall()

        return [dict(row) for row in rows]

    def unread_count(self, account_id: int) -> int:
        from ding_talk_class.dingtalk_oauth import get_bound_identity
        uid = (get_bound_identity(account_id) or {}).get("dingtalk_user_id")
        if not uid:
            return 0
        placeholders = self._notify_placeholders()
        with self._lock:
            row = self._conn.execute(
                f"""
                SELECT COUNT(*) AS count FROM approval_notifications
                WHERE account_id = ? AND staff_id = ? AND delivered_at IS NULL
                  AND change_type IN ({placeholders})
                """,
                (int(account_id), uid, *NOTIFY_CHANGE_TYPES),
            ).fetchone()

        return int(row["count"] or 0) if row is not None else 0

    def mark_delivered(
        self,
        account_id: int,
        event_ids: list[str],
        when: float | None = None,
    ) -> int:
        """把指定的未读通知标记为已送达；返回实际更新条数。"""
        if not event_ids:
            return 0

        delivered = time.time() if when is None else float(when)

        with self._lock:
            try:
                cursor = self._conn.executemany(
                    """
                    UPDATE approval_notifications
                    SET delivered_at = ?
                    WHERE account_id = ?
                      AND event_id = ?
                      AND delivered_at IS NULL
                    """,
                    [
                        (delivered, int(account_id), str(event_id))
                        for event_id in event_ids
                    ],
                )
                self._conn.commit()
                return max(0, int(cursor.rowcount or 0))
            except sqlite3.Error:
                try:
                    self._conn.rollback()
                except sqlite3.Error:
                    pass
                raise

    def close(self) -> None:
        with self._lock:
            try:
                self._conn.close()
            except sqlite3.Error:
                pass


class ApprovalNotifier:
    """把审批事件入队并尝试推送到已登记的 UserSession。"""

    def __init__(self, store: ApprovalNotificationStore):
        self.store = store
        self._sessions: dict[int, Any] = {}
        self._lock = threading.RLock()

    def register_session(self, session: Any) -> int:
        """登记当前会话并补发未读汇总；返回本次汇总数量。"""
        account_id = _session_account_id(session)

        if account_id <= 0 or not _session_can_send(session):
            return 0

        with self._lock:
            self._sessions[account_id] = session
            flushed = self._flush_summary_locked(account_id)

        logger.info(
            f"审批通知会话已登记 account_id={account_id} "
            f"user_id={getattr(session, 'user_id', None)} "
            f"补发未读汇总={flushed}"
        )
        return flushed

    def is_session_registered(self, account_id: int) -> bool:
        """当前账号是否有可用于实时推送的在线会话。"""
        key = int(account_id or 0)

        if key <= 0:
            return False

        with self._lock:
            session = self._sessions.get(key)

            if session is None:
                return False

            if not _session_can_send(session):
                self._sessions.pop(key, None)
                return False

            return True

    def unregister_session(
        self,
        account_id: int,
        session: Any = None,
    ) -> None:
        """会话关闭时移除登记；传入 session 时只移除同一个对象。"""
        key = int(account_id or 0)

        if key <= 0:
            return

        with self._lock:
            current = self._sessions.get(key)

            if current is None:
                return

            if session is not None and current is not session:
                return

            self._sessions.pop(key, None)

    def _flush_summary_locked(self, account_id: int) -> int:
        session = self._sessions.get(account_id)

        if session is None or not _session_can_send(session):
            return 0

        unread = self.store.unread_for_account(account_id)

        if not unread:
            return 0

        count = len(unread)
        event = build_approval_summary_event(account_id, count, session)

        if not self._send(session, event):
            if not _session_can_send(session):
                self._sessions.pop(account_id, None)
            return 0

        self.store.mark_delivered(
            account_id,
            [str(row["event_id"]) for row in unread],
        )
        logger.info(
            f"已发送审批未读汇总 account_id={account_id} count={count}"
        )
        return count

    def notify_approval_event(self, record: dict[str, Any]) -> int:
        """为所有匹配账号入队，并在有在线会话时立即推送。

        只推送新的待审批任务（start）；finish/cancel 仅保留在事件库。
        返回成功实时推送的账号数量。没有会话的账号记录保留为未读，
        等待下次登记会话时汇总补发。
        """
        staff_id = str(record.get("staff_id") or "").strip()
        event_id = str(record.get("event_id") or "").strip()
        change_type = str(record.get("change_type") or "").strip()
        is_new_task = record.get("is_new_task")

        if not staff_id or not event_id:
            return 0

        if not should_notify_change(change_type, is_new_task):
            logger.info(
                f"审批通知跳过（非待审批提醒范围） event_id={event_id} "
                f"staff_id={staff_id} change_type={change_type or '空'}"
            )
            return 0

        account_ids = self.store.accounts_for_staff(staff_id)

        if not account_ids:
            logger.info(
                f"审批通知未匹配到接收账号 event_id={event_id} "
                f"staff_id={staff_id} change_type={change_type}"
            )
            return 0

        delivered_count = 0

        with self._lock:
            for account_id in account_ids:
                try:
                    inserted = self.store.add_notification(
                        account_id,
                        record,
                    )
                except Exception:
                    logger.exception(
                        f"写入审批通知失败 account_id={account_id} "
                        f"event_id={event_id}"
                    )
                    continue

                if not inserted:
                    logger.info(
                        f"审批通知未新增（已存在或重复） account_id={account_id} "
                        f"event_id={event_id} "
                        f"task_id={record.get('task_id') or ''}"
                    )
                    continue

                logger.info(
                    f"审批通知已入队 account_id={account_id} "
                    f"event_id={event_id} change_type={change_type} "
                    f"title={record.get('title') or ''}"
                )

                session = self._sessions.get(account_id)

                if session is None:
                    logger.info(
                        f"审批通知保留未读（无在线会话） account_id={account_id} "
                        f"event_id={event_id}"
                    )
                    continue

                if not _session_can_send(session):
                    self._sessions.pop(account_id, None)
                    logger.info(
                        f"审批通知保留未读（会话不可用） account_id={account_id} "
                        f"event_id={event_id}"
                    )
                    continue

                event = build_approval_notification_event(
                    record,
                    account_id,
                    session,
                )

                if self._send(session, event):
                    self.store.mark_delivered(account_id, [event_id])
                    delivered_count += 1
                    logger.info(
                        f"审批通知已实时推送 account_id={account_id} "
                        f"user_id={getattr(session, 'user_id', None)} "
                        f"event_id={event_id} text={event.get('text') or ''}"
                    )
                else:
                    logger.warning(
                        f"审批通知实时推送失败，保留未读 account_id={account_id} "
                        f"event_id={event_id}"
                    )
                    if not _session_can_send(session):
                        self._sessions.pop(account_id, None)

        return delivered_count

    @staticmethod
    def _send(session: Any, event: dict[str, Any]) -> bool:
        try:
            return bool(session.send(event))
        except Exception:
            logger.exception("发送审批通知到 App 失败")
            return False

    def unread_count(self, account_id: int) -> int:
        return self.store.unread_count(account_id)

    def close(self) -> None:
        self.store.close()


_notifier: ApprovalNotifier | None = None
_notifier_lock = threading.Lock()


def get_notifier() -> ApprovalNotifier:
    """返回进程级通知单例（复用监控事件库所在的 SQLite）。"""
    global _notifier

    if _notifier is not None:
        return _notifier

    with _notifier_lock:
        if _notifier is None:
            store = ApprovalNotificationStore()
            _notifier = ApprovalNotifier(store)

        return _notifier


def notify_approval_event(record: dict[str, Any]) -> int:
    """监控模块事件回调入口；内部异常不影响监控 ACK。"""
    try:
        return get_notifier().notify_approval_event(record)
    except Exception:
        logger.exception("处理审批待办通知失败")
        return 0


def register_session(session: Any) -> int:
    """由监控工具在当前 UserSession 上下文中调用。"""
    try:
        return get_notifier().register_session(session)
    except Exception:
        logger.exception("登记审批通知会话失败")
        return 0


def get_unread_count(account_id: int) -> int:
    try:
        return get_notifier().unread_count(account_id)
    except Exception:
        logger.exception("查询审批未读通知数量失败")
        return 0


def is_session_registered(account_id: int) -> bool:
    try:
        return get_notifier().is_session_registered(account_id)
    except Exception:
        logger.exception("查询审批通知会话登记状态失败")
        return False


def has_notification(
    account_id: int,
    staff_id: str,
    process_instance_id: str,
    task_id: str,
    change_type: str = "start",
) -> bool:
    try:
        return get_notifier().store.has_notification(
            account_id,
            staff_id,
            process_instance_id,
            task_id,
            change_type,
        )
    except Exception:
        logger.exception("查询审批通知记录失败")
        return False


def unregister_session(account_id: int, session: Any = None) -> None:
    try:
        get_notifier().unregister_session(account_id, session)
    except Exception:
        logger.exception("移除审批通知会话登记失败")


__all__ = [
    "ApprovalNotificationStore",
    "ApprovalNotifier",
    "NOTIFY_CHANGE_TYPES",
    "should_notify_change",
    "build_approval_notification_event",
    "build_approval_summary_event",
    "get_notifier",
    "notify_approval_event",
    "register_session",
    "unregister_session",
    "is_session_registered",
    "has_notification",
    "get_unread_count",
]
