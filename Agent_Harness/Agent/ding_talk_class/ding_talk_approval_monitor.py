"""钉钉审批事件监控（Agent 侧独立封装）。

本模块只负责钉钉审批事件监控的业务逻辑，不修改现有钉钉工具文件：

- 通过钉钉 Stream 订阅 ``bpms_task_change`` 事件；
- 支持多个 App 账号绑定不同钉钉 userId，一个 App 账号也可以登记多个
  dingtalk userId；
- 事件、完整详情、监控目标映射都保存在本地 SQLite 中，作为后续查询资料；
- 保留原 ``monitor_approval_stream.py`` 的去重、任务状态跟踪、详情查询
  和日志输出行为。

工具包装在 ``ding_talk_approval_monitor_tools.py`` 中，由 ``tools.py``
只做一次注册调用。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import sqlite3
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

import dingtalk_stream
from dingtalk_stream import AckMessage

from ding_talk_class.dingtalk_oauth import get_bound_identity, list_bound_identities
from config import (
    DATASETS_ROOT,
    DINGTALK_CLIENT_ID,
    DINGTALK_CLIENT_SECRET,
)


logger = logging.getLogger("agent_engine")


EVENT_TYPE_BPMS_TASK_CHANGE = "bpms_task_change"

# 与原脚本一致：日志中输出原始事件 JSON；可用环境变量关闭。
PRINT_RAW_EVENT = os.getenv(
    "DINGTALK_APPROVAL_MONITOR_PRINT_RAW",
    "true",
).strip().lower() in ("1", "true", "yes", "on")


INSTANCE_STATUS_NAMES = {
    "RUNNING": "审批中",
    "COMPLETED": "审批完成",
    "TERMINATED": "已撤销",
}

TASK_STATUS_NAMES = {
    "NEW": "未启动",
    "RUNNING": "待处理",
    "PAUSED": "已暂停",
    "COMPLETED": "已完成",
    "CANCELED": "已取消",
    "TERMINATED": "已终止",
}

RESULT_NAMES = {
    "agree": "同意",
    "refuse": "拒绝",
    "redirect": "转交",
    "audit": "办理",
    "AGREE": "同意",
    "REFUSE": "拒绝",
    "REDIRECTED": "转交",
    "NONE": "未处理",
}


# ============================================================
# 与原脚本一致的显示辅助函数
# ============================================================


def format_timestamp(timestamp: Any) -> str:
    """将毫秒或秒级时间戳转换为本地时间；无法解析时原样返回。"""
    if timestamp in (None, ""):
        return "无"

    try:
        if isinstance(timestamp, (int, float)) or str(timestamp).strip().isdigit():
            value = float(timestamp)

            if value < 10_000_000_000:
                value *= 1000

            return datetime.fromtimestamp(value / 1000).strftime(
                "%Y-%m-%d %H:%M:%S"
            )
    except (TypeError, ValueError, OSError, OverflowError):
        pass

    return str(timestamp)


def format_value(value: Any) -> str:
    """将普通字段或复杂控件值转换为可读文本。"""
    if value is None:
        return ""

    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, indent=2, default=str)

    return str(value)


def change_type_label(change_type: str, is_new_task: bool | None = None) -> str:
    """把任务变化类型转换为中文展示文本。"""
    if change_type == "start":
        if is_new_task is False:
            return "待审批任务发生更新"
        return "收到新的待审批"

    if change_type == "finish":
        return "已处理或转交"

    if change_type == "cancel":
        return "待审批已取消"

    return f"状态变化（{change_type or '未知'}）"


# ============================================================
# SQLite 事件与监控目标存储
# ============================================================


def _default_event_db_path() -> Path:
    return DATASETS_ROOT / "DingTalk" / "approval_events.db"


def _row_to_record(row: sqlite3.Row) -> dict[str, Any]:
    payload: Any = {}

    try:
        payload = json.loads(row["payload_json"] or "{}")
    except (TypeError, ValueError):
        payload = {}

    detail = None

    if row["detail_json"]:
        try:
            detail = json.loads(row["detail_json"])
        except (TypeError, ValueError):
            detail = None

    is_new_task = row["is_new_task"]

    return {
        "event_id": row["event_id"],
        "staff_id": row["staff_id"],
        "change_type": row["change_type"],
        "process_instance_id": row["process_instance_id"],
        "task_id": row["task_id"],
        "title": row["title"],
        "process_code": row["process_code"],
        "payload": payload,
        "detail": detail,
        "detail_error": row["detail_error"],
        "active_task_count": int(row["active_task_count"] or 0),
        "is_new_task": None if is_new_task is None else bool(is_new_task),
        "received_at": row["received_at"],
        "updated_at": row["updated_at"],
    }


def _row_to_target(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "accountId": int(row["account_id"]),
        "userId": row["dingtalk_user_id"],
        "userName": row["user_name"] or "",
        "enabled": bool(row["enabled"]),
        "createdAt": row["created_at"],
        "updatedAt": row["updated_at"],
    }


class ApprovalEventStore:
    """审批事件 + App账号/钉钉账号映射存储。"""

    def __init__(self, db_path: Path | None = None):
        self.db_path = Path(db_path) if db_path else _default_event_db_path()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)

        self._lock = threading.Lock()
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
                CREATE TABLE IF NOT EXISTS approval_events (
                    event_id TEXT PRIMARY KEY,
                    staff_id TEXT NOT NULL,
                    change_type TEXT NOT NULL DEFAULT '',
                    process_instance_id TEXT NOT NULL DEFAULT '',
                    task_id TEXT NOT NULL DEFAULT '',
                    title TEXT NOT NULL DEFAULT '',
                    process_code TEXT NOT NULL DEFAULT '',
                    payload_json TEXT NOT NULL DEFAULT '{}',
                    detail_json TEXT,
                    detail_error TEXT NOT NULL DEFAULT '',
                    active_task_count INTEGER NOT NULL DEFAULT 0,
                    is_new_task INTEGER,
                    received_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                )
                """
            )
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS approval_monitor_targets (
                    account_id INTEGER NOT NULL,
                    dingtalk_user_id TEXT NOT NULL,
                    user_name TEXT NOT NULL DEFAULT '',
                    enabled INTEGER NOT NULL DEFAULT 1,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    PRIMARY KEY (account_id, dingtalk_user_id)
                )
                """
            )
            self._conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_approval_events_staff_time
                ON approval_events (staff_id, received_at DESC)
                """
            )
            self._conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_approval_targets_user
                ON approval_monitor_targets (dingtalk_user_id)
                """
            )
            self._conn.commit()

    # -------------------- 监控目标 --------------------

    def upsert_target(
        self,
        account_id: int,
        staff_id: str,
        user_name: str = "",
    ) -> None:
        """登记 App 账号与钉钉 userId 的映射并启用监控。"""
        uid = str(staff_id or "").strip()

        if not uid:
            raise ValueError("钉钉 userId 不能为空")

        now = time.time()
        name = str(user_name or "").strip()
        account = max(0, int(account_id or 0))

        with self._lock:
            try:
                self._conn.execute(
                    "UPDATE approval_monitor_targets SET enabled=0 "
                    "WHERE account_id=? AND dingtalk_user_id<>? AND enabled=1",
                    (account, uid),
                )
                self._conn.execute(
                    """
                    INSERT INTO approval_monitor_targets (
                        account_id, dingtalk_user_id, user_name,
                        enabled, created_at, updated_at
                    ) VALUES (?, ?, ?, 1, ?, ?)
                    ON CONFLICT(account_id, dingtalk_user_id) DO UPDATE SET
                        user_name = CASE
                            WHEN excluded.user_name <> ''
                            THEN excluded.user_name
                            ELSE approval_monitor_targets.user_name
                        END,
                        enabled = 1,
                        updated_at = excluded.updated_at
                    """,
                    (account, uid, name, now, now),
                )
                self._conn.commit()
            except sqlite3.Error:
                try:
                    self._conn.rollback()
                except sqlite3.Error:
                    pass
                raise

    def disable_target(self, account_id: int, staff_id: str) -> None:
        """停止某个映射的后续采集，但保留映射和历史资料。"""
        with self._lock:
            try:
                self._conn.execute(
                    """
                    UPDATE approval_monitor_targets
                    SET enabled = 0, updated_at = ?
                    WHERE account_id = ? AND dingtalk_user_id = ?
                    """,
                    (time.time(), int(account_id or 0), str(staff_id or "")),
                )
                self._conn.commit()
            except sqlite3.Error:
                try:
                    self._conn.rollback()
                except sqlite3.Error:
                    pass
                raise

    def list_targets(
        self,
        *,
        enabled_only: bool = False,
        account_id: int | None = None,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []

        if enabled_only:
            clauses.append("enabled = 1")

        if account_id is not None:
            clauses.append("account_id = ?")
            params.append(int(account_id))

        sql = "SELECT * FROM approval_monitor_targets"

        if clauses:
            sql += " WHERE " + " AND ".join(clauses)

        sql += " ORDER BY account_id, dingtalk_user_id"

        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()

        bindings = list_bound_identities()
        return [
            _row_to_target(row) for row in rows
            if row["account_id"] > 0 and row["dingtalk_user_id"]
            and bindings.get(row["account_id"], {}).get("dingtalk_user_id") == row["dingtalk_user_id"]
        ]

    def enabled_target_ids(self) -> set[str]:
        return {
            item["userId"]
            for item in self.list_targets(enabled_only=True)
            if item["userId"]
        }

    def enabled_target_names(self) -> dict[str, str]:
        names: dict[str, str] = {}

        for item in self.list_targets(enabled_only=True):
            uid = item["userId"]
            name = item["userName"]

            if uid and (name or uid not in names):
                names[uid] = name or uid

        return names

    def target_name(self, account_id: int, staff_id: str = "") -> str:
        uid = str(staff_id or "").strip()

        for item in self.list_targets(account_id=int(account_id or 0)):
            if not uid or item["userId"] == uid:
                if item["userName"]:
                    return item["userName"]

        return ""

    # -------------------- 事件 --------------------

    def save_event(
        self,
        *,
        event_id: str,
        staff_id: str,
        change_type: str,
        process_instance_id: str,
        task_id: str,
        title: str,
        process_code: str,
        payload: dict[str, Any] | None,
        active_task_count: int,
        is_new_task: bool | None,
        received_at: float | None = None,
    ) -> bool:
        """写入事件；event_id 已存在时返回 False（完整保留去重功能）。"""
        now = time.time()
        received = float(received_at) if received_at else now

        with self._lock:
            try:
                cursor = self._conn.execute(
                    """
                    INSERT OR IGNORE INTO approval_events (
                        event_id, staff_id, change_type,
                        process_instance_id, task_id, title, process_code,
                        payload_json, active_task_count, is_new_task,
                        received_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        str(event_id),
                        str(staff_id),
                        str(change_type or ""),
                        str(process_instance_id or ""),
                        str(task_id or ""),
                        str(title or ""),
                        str(process_code or ""),
                        json.dumps(
                            payload or {},
                            ensure_ascii=False,
                            default=str,
                        ),
                        int(active_task_count),
                        None if is_new_task is None else int(bool(is_new_task)),
                        received,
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

    def update_detail(
        self,
        event_id: str,
        detail: dict[str, Any] | None = None,
        error: str = "",
    ) -> None:
        detail_json = (
            json.dumps(detail, ensure_ascii=False, default=str)
            if detail is not None
            else None
        )

        with self._lock:
            try:
                self._conn.execute(
                    """
                    UPDATE approval_events
                    SET detail_json = ?, detail_error = ?, updated_at = ?
                    WHERE event_id = ?
                    """,
                    (detail_json, str(error or ""), time.time(), str(event_id)),
                )
                self._conn.commit()
            except sqlite3.Error:
                try:
                    self._conn.rollback()
                except sqlite3.Error:
                    pass
                raise

    def get_event(self, event_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM approval_events WHERE event_id = ?",
                (str(event_id),),
            ).fetchone()

        return _row_to_record(row) if row is not None else None

    def list_events(
        self,
        *,
        staff_id: str = "",
        limit: int = 20,
        since: float | None = None,
    ) -> list[dict[str, Any]]:
        try:
            limit = int(limit)
        except (TypeError, ValueError):
            limit = 20

        limit = max(1, min(limit, 200))

        clauses: list[str] = []
        params: list[Any] = []

        staff = str(staff_id or "").strip()

        if staff:
            clauses.append("staff_id = ?")
            params.append(staff)

        if since is not None:
            clauses.append("received_at >= ?")
            params.append(float(since))

        sql = "SELECT * FROM approval_events"

        if clauses:
            sql += " WHERE " + " AND ".join(clauses)

        sql += " ORDER BY received_at DESC, rowid DESC LIMIT ?"
        params.append(limit)

        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()

        return [_row_to_record(row) for row in rows]

    def list_events_for_account(
        self,
        account_id: int,
        *,
        staff_id: str = "",
        limit: int = 20,
        since: float | None = None,
    ) -> list[dict[str, Any]]:
        """仅查询当前绑定身份的事件。"""
        staff_id = _bound_user(account_id, staff_id)
        if not staff_id:
            return []
        try:
            limit = int(limit)
        except (TypeError, ValueError):
            limit = 20

        limit = max(1, min(limit, 200))

        clauses = [
            """
            EXISTS (
                SELECT 1 FROM approval_monitor_targets t
                WHERE t.account_id = ?
                  AND t.dingtalk_user_id = e.staff_id
            )
            """
        ]
        params: list[Any] = [int(account_id)]

        staff = str(staff_id or "").strip()

        if staff:
            clauses.append("e.staff_id = ?")
            params.append(staff)

        if since is not None:
            clauses.append("e.received_at >= ?")
            params.append(float(since))

        sql = (
            "SELECT e.* FROM approval_events e WHERE "
            + " AND ".join(clauses)
            + " ORDER BY e.received_at DESC, e.rowid DESC LIMIT ?"
        )
        params.append(limit)

        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()

        return [_row_to_record(row) for row in rows]

    def close(self) -> None:
        with self._lock:
            try:
                self._conn.close()
            except sqlite3.Error:
                pass


# ============================================================
# 报告文本（与原脚本的终端输出保持一致）
# ============================================================


def build_basic_report(
    data: dict[str, Any],
    staff_name: str,
    staff_id: str,
    change_type: str,
    is_new_task: bool | None,
    active_task_count: int,
    print_raw_event: bool,
) -> str:
    lines = ["", "=" * 72]

    if change_type == "start":
        if is_new_task is False:
            lines.append(f"🔔 {staff_name} 的待审批任务发生更新")
        else:
            lines.append(f"🔔 {staff_name} 收到新的待审批表单！")
    elif change_type == "finish":
        lines.append(f"📌 {staff_name} 的一条审批任务已处理或转交")
    elif change_type == "cancel":
        lines.append(f"📌 {staff_name} 的一条待审批任务已取消")
    else:
        lines.append(
            f"📌 {staff_name} 的审批任务发生状态变化："
            f"{change_type or '未知'}"
        )

    lines.extend([
        f"事件类型：{change_type or '未知'}",
        f"审批人：{staff_name}",
        f"审批人 userId：{staff_id}",
        f"任务 ID：{data.get('taskId') or '无'}",
        f"实例 ID：{data.get('processInstanceId') or '无'}",
        f"任务创建时间：{format_timestamp(data.get('createTime'))}",
    ])

    if data.get("finishTime"):
        lines.append(
            f"任务结束时间：{format_timestamp(data.get('finishTime'))}"
        )

    event_result = data.get("result")

    if event_result:
        lines.append(
            "事件结果："
            + str(RESULT_NAMES.get(str(event_result), event_result))
        )

    if data.get("remark"):
        lines.append(f"审批意见：{data['remark']}")

    lines.append(f"本地记录的待处理任务数：{active_task_count}")

    if print_raw_event:
        lines.append("")
        lines.append("---------- 原始事件 ----------")
        lines.append(
            json.dumps(data, ensure_ascii=False, indent=2, default=str)
        )

    lines.append("=" * 72)
    return "\n".join(lines)


def build_detail_report(
    detail: dict[str, Any],
    event_data: dict[str, Any],
    staff_id: str,
) -> str:
    """输出审批实例、表单字段和当前用户任务详情（字段与原脚本一致）。"""
    lines = ["", "---------- 审批实例详情 ----------"]

    status = str(detail.get("status") or "")
    result = str(detail.get("result") or "")

    lines.append(
        f"审批标题：{detail.get('title') or event_data.get('title') or '无'}"
    )
    lines.append(f"实例 ID：{event_data.get('processInstanceId') or '无'}")
    lines.append(f"模板 Code：{event_data.get('processCode') or '无'}")
    lines.append(
        "实例状态：" + INSTANCE_STATUS_NAMES.get(status, status or "未知")
    )

    if result:
        lines.append("审批结果：" + RESULT_NAMES.get(result, result))

    lines.append(f"发起人 userId：{detail.get('originatorUserId') or '无'}")
    lines.append(f"发起人部门：{detail.get('originatorDeptName') or '无'}")
    lines.append(f"实例创建时间：{detail.get('createTime') or '无'}")
    lines.append(f"实例结束时间：{detail.get('finishTime') or '无'}")

    form_values = detail.get("formComponentValues") or []

    lines.append("")
    lines.append("---------- 表单字段 ----------")

    if not form_values:
        lines.append("未返回表单字段")
    else:
        for index, component in enumerate(form_values, start=1):
            if not isinstance(component, dict):
                continue

            name = component.get("name") or f"字段{index}"
            value = format_value(component.get("value"))
            component_type = component.get("componentType") or "未知类型"

            lines.append(f"{index}. {name}")
            lines.append(f"   控件类型：{component_type}")
            lines.append(f"   字段值：{value or '空'}")

            ext_value = component.get("extValue")

            if ext_value:
                lines.append("   扩展值：" + format_value(ext_value))

    tasks = detail.get("tasks") or []
    target_tasks = [
        task
        for task in tasks
        if isinstance(task, dict)
        and str(task.get("userId") or "") == staff_id
    ]

    lines.append("")
    lines.append("---------- 当前用户的任务记录 ----------")

    if not target_tasks:
        lines.append("实例详情中未找到该用户的任务记录")
    else:
        for task in target_tasks:
            task_status = str(task.get("status") or "")
            task_result = str(task.get("result") or "")

            lines.append(f"任务 ID：{task.get('taskId') or '无'}")
            lines.append(
                "任务状态："
                + TASK_STATUS_NAMES.get(
                    task_status,
                    task_status or "未知",
                )
            )

            if task_result:
                lines.append(
                    "任务结果："
                    + RESULT_NAMES.get(task_result, task_result)
                )

            lines.append(f"开始时间：{task.get('createTime') or '无'}")
            lines.append(f"结束时间：{task.get('finishTime') or '无'}")

            pc_url = task.get("pcUrl")

            if pc_url:
                lines.append(f"PC 详情地址：{pc_url}")

            lines.append("")

    lines.append("=" * 72)
    return "\n".join(lines)


def build_detail_error_report(error: Any) -> str:
    return "\n".join([
        "",
        "---------- 详情获取失败 ----------",
        str(error),
        "事件本身已成功接收。请检查 Workflow.Instance.Read 权限。",
        "=" * 72,
    ])


# ============================================================
# 后台事件处理
# ============================================================


async def fetch_instance_detail(process_instance_id: str) -> dict[str, Any]:
    """复用引擎现有钉钉异步接口查询实例详情。"""
    from dingtalk_tools import _get_loop, _prepare_env
    from ding_talk_class import ding_talk_mcp_tools

    _prepare_env()
    loop = _get_loop()
    future = asyncio.run_coroutine_threadsafe(
        ding_talk_mcp_tools.get_instance_detail(process_instance_id),
        loop,
    )
    return await asyncio.wrap_future(future)


class ApprovalMonitorEventHandler(dingtalk_stream.EventHandler):
    """把钉钉审批事件写入事件库并输出与原脚本一致的日志。"""

    def __init__(
        self,
        store: ApprovalEventStore,
        targets,
        target_names=None,
        detail_fetcher: Callable[[str], Any] | None = None,
        print_raw_event: bool = PRINT_RAW_EVENT,
        event_listener: Callable[[dict[str, Any]], None] | None = None,
        event_callback: Callable[[], None] | None = None,
    ):
        super().__init__()

        self.store = store

        if callable(targets):
            self._target_provider = targets
        else:
            static_targets = {
                str(item).strip()
                for item in (targets or [])
                if str(item).strip()
            }
            self._target_provider = lambda: set(static_targets)

        if callable(target_names):
            self._target_name_provider = target_names
        elif isinstance(target_names, dict):
            static_names = {
                str(key).strip(): str(value).strip()
                for key, value in target_names.items()
                if str(key).strip()
            }
            self._target_name_provider = lambda: dict(static_names)
        else:
            self._target_name_provider = lambda: {}

        self.detail_fetcher = detail_fetcher or fetch_instance_detail
        self.print_raw_event = bool(print_raw_event)
        self.event_listener = event_listener
        self.event_callback = event_callback

        # 每个钉钉 userId 维护自己的待处理任务集合，与原脚本单用户语义一致，
        # 同时避免多个账号的 taskId 互相干扰。
        self.active_tasks: dict[str, dict[str, dict[str, Any]]] = {}
        self._active_lock = threading.Lock()
        self._background_tasks: set[asyncio.Task] = set()

    def _staff_name(self, staff_id: str) -> str:
        try:
            names = self._target_name_provider() or {}
        except Exception:
            names = {}

        name = str(names.get(staff_id) or "").strip()
        return name or staff_id

    @staticmethod
    def get_task_key(data: dict[str, Any], staff_id: str) -> str:
        task_id = data.get("taskId")

        if task_id not in (None, ""):
            return str(task_id)

        return ":".join(
            [
                str(data.get("processInstanceId", "")),
                str(data.get("activityId", "")),
                staff_id,
            ]
        )

    def active_task_count(self, staff_id: str | None = None) -> int:
        with self._active_lock:
            if staff_id:
                return len(self.active_tasks.get(staff_id, {}))

            return sum(len(tasks) for tasks in self.active_tasks.values())

    @staticmethod
    def _next_active_tasks(
        active_tasks: dict[str, dict[str, dict[str, Any]]],
        data: dict[str, Any],
        staff_id: str,
        change_type: str,
    ) -> tuple[dict[str, dict[str, dict[str, Any]]], bool | None, int]:
        next_all = dict(active_tasks)
        staff_tasks = dict(active_tasks.get(staff_id, {}))
        key = ApprovalMonitorEventHandler.get_task_key(data, staff_id)

        if change_type == "start":
            is_new = key not in staff_tasks
            staff_tasks[key] = dict(data)
            next_all[staff_id] = staff_tasks
            return next_all, is_new, len(staff_tasks)

        if change_type in ("finish", "cancel"):
            staff_tasks.pop(key, None)
            next_all[staff_id] = staff_tasks
            return next_all, None, len(staff_tasks)

        next_all[staff_id] = staff_tasks
        return next_all, None, len(staff_tasks)

    def _emit_event_listener(self, record: dict[str, Any]) -> None:
        """通知已写入事件库后，把精简记录交给通知模块。"""
        if self.event_listener is None:
            logger.info(
                "审批事件未配置通知回调 "
                f"event_id={record.get('event_id')}"
            )
            return

        try:
            self.event_listener(record)
        except Exception:
            logger.exception("执行审批事件通知回调失败")

    async def process(self, event) -> tuple[int, str]:
        """Stream SDK 收到事件后调用；处理过程不抛异常，避免重复推送。"""
        try:
            headers = getattr(event, "headers", None)
            event_type = getattr(headers, "event_type", "") or ""

            if event_type != EVENT_TYPE_BPMS_TASK_CHANGE:
                return AckMessage.STATUS_OK, "OK"

            raw_data = getattr(event, "data", None)
            data = raw_data if isinstance(raw_data, dict) else {}

            staff_id = str(
                data.get("staffId") or data.get("staffid") or ""
            ).strip()
            change_type = str(data.get("type") or "").strip()
            process_instance_id = str(
                data.get("processInstanceId") or ""
            ).strip()
            task_id = str(data.get("taskId") or "").strip()

            if self.event_callback is not None:
                try:
                    self.event_callback()
                except Exception:
                    logger.exception("执行审批事件到达回调失败")

            logger.info(
                "收到钉钉审批事件 "
                f"staff_id={staff_id or '空'} type={change_type or '空'} "
                f"instance_id={process_instance_id or '空'} "
                f"task_id={task_id or '空'}"
            )

            if not staff_id or staff_id not in self._target_provider():
                logger.info(
                    "忽略非监控目标的钉钉审批事件 "
                    f"staff_id={staff_id or '空'} type={change_type or '空'} "
                    f"instance_id={process_instance_id or '空'}"
                )
                return AckMessage.STATUS_OK, "OK"

            header_event_id = str(
                getattr(headers, "event_id", "") or ""
            ).strip()

            if header_event_id:
                event_id = header_event_id
            else:
                raw_text = json.dumps(
                    data,
                    ensure_ascii=False,
                    sort_keys=True,
                    default=str,
                )
                digest = hashlib.sha1(
                    raw_text.encode("utf-8")
                ).hexdigest()[:16]
                event_id = f"local-{digest}-{uuid.uuid4().hex[:8]}"

            with self._active_lock:
                next_tasks, is_new_task, active_count = self._next_active_tasks(
                    self.active_tasks,
                    data,
                    staff_id,
                    change_type,
                )

            received_at = time.time()

            inserted = self.store.save_event(
                event_id=event_id,
                staff_id=staff_id,
                change_type=change_type,
                process_instance_id=process_instance_id,
                task_id=task_id,
                title=str(data.get("title") or ""),
                process_code=str(data.get("processCode") or ""),
                payload=data,
                active_task_count=active_count,
                is_new_task=is_new_task,
                received_at=received_at,
            )

            if not inserted:
                logger.info(
                    "忽略重复钉钉审批事件 "
                    f"event_id={event_id} staff_id={staff_id} "
                    f"type={change_type}"
                )
                return AckMessage.STATUS_OK, "OK"

            with self._active_lock:
                self.active_tasks = next_tasks

            logger.info(
                "钉钉审批事件已保存 "
                f"event_id={event_id} staff_id={staff_id} "
                f"type={change_type or '空'} "
                f"is_new_task={is_new_task} active_count={active_count}"
            )

            staff_name = self._staff_name(staff_id)

            logger.info(
                build_basic_report(
                    data,
                    staff_name,
                    staff_id,
                    change_type,
                    is_new_task,
                    active_count,
                    self.print_raw_event,
                )
            )

            self._emit_event_listener({
                "event_id": event_id,
                "staff_id": staff_id,
                "change_type": change_type,
                "change_label": change_type_label(
                    change_type,
                    is_new_task,
                ),
                "process_instance_id": process_instance_id,
                "task_id": task_id,
                "title": str(data.get("title") or ""),
                "is_new_task": is_new_task,
                "received_at": received_at,
            })

            if process_instance_id:
                detail_task = asyncio.create_task(
                    self._enrich_detail(
                        event_id,
                        process_instance_id,
                        data,
                        staff_id,
                    )
                )
                self._background_tasks.add(detail_task)
                detail_task.add_done_callback(
                    self._background_tasks.discard
                )

            return AckMessage.STATUS_OK, "OK"

        except Exception as error:
            # 与原脚本一致：事件已收到，内部错误只记录，不自动操作审批。
            raw = None

            try:
                raw = getattr(event, "data", None)
            except Exception:
                raw = None

            logger.exception(f"处理钉钉审批事件时发生异常：{error}")

            try:
                logger.info(
                    json.dumps(raw, ensure_ascii=False, indent=2, default=str)
                )
            except Exception:
                pass

            return AckMessage.STATUS_OK, "OK"

    async def _enrich_detail(
        self,
        event_id: str,
        process_instance_id: str,
        event_data: dict[str, Any],
        staff_id: str,
    ) -> None:
        """后台查询详情并写库、输出详情日志。"""
        try:
            detail = await self.detail_fetcher(process_instance_id)

            if not isinstance(detail, dict):
                raise RuntimeError(
                    f"审批实例详情返回格式异常：{detail}"
                )

            self.store.update_detail(event_id, detail, "")

            logger.info(
                build_detail_report(detail, event_data, staff_id)
            )
        except Exception as error:
            logger.warning(
                "查询钉钉审批详情失败 "
                f"event_id={event_id} instance_id={process_instance_id} "
                f"error={error}"
            )

            try:
                self.store.update_detail(event_id, None, str(error))
            except Exception:
                logger.exception(
                    f"保存钉钉审批详情失败原因失败 event_id={event_id}"
                )

            logger.info(build_detail_error_report(error))


# ============================================================
# 后台服务
# ============================================================


class _StreamLifecycleLogHandler(logging.Handler):
    """把 DingTalk Stream SDK 日志转给 Service 更新连接状态。"""

    def __init__(self, service: "ApprovalMonitorService"):
        super().__init__(level=logging.INFO)
        self.service = service

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self.service._on_stream_log(
                record.levelno,
                record.getMessage(),
            )
        except Exception:
            pass


class ApprovalMonitorService:
    """进程级钉钉审批 Stream 监控服务。"""

    def __init__(
        self,
        store: ApprovalEventStore,
        *,
        client_id: str | None = None,
        client_secret: str | None = None,
        print_raw_event: bool = PRINT_RAW_EVENT,
        event_listener: Callable[[dict[str, Any]], None] | None = None,
        on_stream_connected: Callable[[], None] | None = None,
    ):
        self.store = store
        self.client_id = str(
            DINGTALK_CLIENT_ID if client_id is None else client_id
        ).strip()
        self.client_secret = str(
            DINGTALK_CLIENT_SECRET
            if client_secret is None
            else client_secret
        ).strip()
        self.print_raw_event = bool(print_raw_event)
        self.event_listener = event_listener
        self._on_stream_connected = on_stream_connected

        self._thread: threading.Thread | None = None
        self._handler: ApprovalMonitorEventHandler | None = None
        self._client = None
        self._last_error = ""
        self._stopping = False

        self._lifecycle_lock = threading.Lock()
        self._stream_connected = False
        self._connected_at = 0.0
        self._last_event_at = 0.0
        self._connect_attempts = 0
        self._reconnect_count = 0

    # -------------------- 生命周期 --------------------

    def start(self) -> bool:
        if not self.client_id or not self.client_secret:
            raise RuntimeError(
                "钉钉应用未配置：请检查 .env 中的 "
                "DINGTALK_CLIENT_ID / DINGTALK_CLIENT_SECRET"
            )

        if self._thread is not None and self._thread.is_alive():
            return True

        self._stopping = False
        self._thread = threading.Thread(
            target=self._run,
            name="dingtalk-approval-monitor",
            daemon=True,
        )
        self._thread.start()
        return True

    def _on_event_received(self) -> None:
        with self._lifecycle_lock:
            self._last_event_at = time.time()

    def _on_stream_log(self, levelno: int, message: str) -> None:
        lower = message.lower()
        now = time.time()
        trigger_reconcile = False

        with self._lifecycle_lock:
            if "open connection, url=" in lower:
                if self._connect_attempts > 0:
                    self._reconnect_count += 1
                    logger.info(
                        "钉钉审批 Stream 重新建立连接中 "
                        f"reconnect={self._reconnect_count}"
                    )
                self._connect_attempts += 1
                self._stream_connected = False
            elif "endpoint is" in lower:
                self._stream_connected = True
                self._connected_at = now
                self._last_error = ""
                trigger_reconcile = True
                logger.info(
                    f"钉钉审批 Stream 连接已建立（{message}）"
                )
            elif any(
                key in lower
                for key in (
                    "open connection failed",
                    "network exception",
                    "unknown exception",
                    "received disconnect",
                )
            ):
                if self._stream_connected:
                    logger.warning(
                        f"钉钉审批 Stream 连接断开或异常：{message}"
                    )
                self._stream_connected = False
                self._last_error = message

        if trigger_reconcile and self._on_stream_connected is not None:
            try:
                self._on_stream_connected()
            except Exception:
                logger.exception("Stream 连接成功后的回调执行失败")

    def _run(self) -> None:
        stream_logger = logging.getLogger("agent_engine.dingtalk_stream")
        stream_logger.setLevel(logging.INFO)
        stream_logger.propagate = True
        lifecycle_handler = _StreamLifecycleLogHandler(self)
        stream_logger.addHandler(lifecycle_handler)

        try:
            while not self._stopping:
                try:
                    handler = ApprovalMonitorEventHandler(
                        self.store,
                        self.store.enabled_target_ids,
                        self.store.enabled_target_names,
                        print_raw_event=self.print_raw_event,
                        event_listener=self.event_listener,
                        event_callback=self._on_event_received,
                    )
                    self._handler = handler

                    credential = dingtalk_stream.Credential(
                        self.client_id,
                        self.client_secret,
                    )
                    client = dingtalk_stream.DingTalkStreamClient(
                        credential,
                        logger=stream_logger,
                    )
                    client.register_all_event_handler(handler)
                    self._client = client

                    targets = self.store.list_targets(enabled_only=True)
                    target_text = "、".join(
                        "{name}（App账号 {account}，钉钉 {uid}）".format(
                            name=item["userName"] or item["userId"],
                            account=item["accountId"],
                            uid=item["userId"],
                        )
                        for item in targets
                    ) or "无"

                    logger.info(
                        "\n".join([
                            "=" * 72,
                            "钉钉指定用户待审批任务监控程序",
                            "=" * 72,
                            f"监控人员：{target_text}",
                            "接收事件：bpms_task_change",
                            "程序不会同意、拒绝或修改任何审批",
                            "请保持引擎运行",
                            "=" * 72,
                        ])
                    )

                    client.start_forever()
                except Exception as exc:
                    self._last_error = str(exc)
                    logger.exception("钉钉审批事件监控运行失败")

                if self._stopping:
                    break

                logger.warning("钉钉审批事件监控连接已结束，5 秒后重试")
                time.sleep(5)
        finally:
            stream_logger.removeHandler(lifecycle_handler)
            with self._lifecycle_lock:
                self._stream_connected = False

    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    @property
    def active_task_count(self) -> int:
        handler = self._handler
        return handler.active_task_count() if handler is not None else 0

    @property
    def stream_connected(self) -> bool:
        with self._lifecycle_lock:
            return self._stream_connected

    def status(self) -> dict[str, Any]:
        targets = self.store.list_targets(enabled_only=True)

        with self._lifecycle_lock:
            stream_connected = self._stream_connected
            connected_at = self._connected_at
            last_event_at = self._last_event_at
            reconnect_count = self._reconnect_count
            last_error = self._last_error

        return {
            "running": self.is_running,
            "streamConnected": stream_connected,
            "connectedAt": connected_at,
            "lastEventAt": last_event_at,
            "reconnectCount": reconnect_count,
            "targets": targets,
            "targetCount": len({item["userId"] for item in targets}),
            "activeTaskCount": self.active_task_count,
            "lastError": last_error,
        }


# ============================================================
# 模块级单例与对外函数
# ============================================================


_store: ApprovalEventStore | None = None
_store_lock = threading.Lock()

_service: ApprovalMonitorService | None = None
_service_lock = threading.Lock()


def get_event_store() -> ApprovalEventStore:
    """返回进程级默认事件库（首次调用时创建）。"""
    global _store

    if _store is not None:
        return _store

    with _store_lock:
        if _store is None:
            _store = ApprovalEventStore()

        return _store


def _dispatch_approval_event_notification(record: dict[str, Any]) -> None:
    """把新保存的审批事件交给通知模块（延迟导入避免循环依赖）。"""
    from ding_talk_class import ding_talk_approval_notifier

    ding_talk_approval_notifier.notify_approval_event(record)


def _handle_stream_connected() -> None:
    """Stream 连接（重）建立后触发一次对账，补偿断线期间丢失的事件。"""
    try:
        from ding_talk_class.ding_talk_approval_reconcile import (
            schedule_reconcile_all,
        )

        schedule_reconcile_all(reason="stream_connected")
    except Exception:
        logger.exception("Stream 连接后触发审批事件对账失败")


def _start_reconcile_support() -> None:
    """启动定期对账线程（延迟导入，避免循环依赖）。"""
    try:
        from ding_talk_class.ding_talk_approval_reconcile import (
            start_reconcile_worker,
        )

        start_reconcile_worker()
    except Exception:
        logger.exception("启动审批事件对账线程失败")


def _schedule_account_reconcile(account: int, uid: str, reason: str) -> None:
    try:
        from ding_talk_class.ding_talk_approval_reconcile import (
            schedule_reconcile,
        )

        schedule_reconcile(account, uid, reason=reason)
    except Exception:
        logger.exception(
            f"触发审批事件对账失败 account_id={account} uid={uid}"
        )


def _get_or_create_service(store: ApprovalEventStore) -> ApprovalMonitorService:
    global _service

    with _service_lock:
        if _service is None:
            _service = ApprovalMonitorService(
                store,
                event_listener=_dispatch_approval_event_notification,
                on_stream_connected=_handle_stream_connected,
            )

        return _service


def _bound_user(account_id, requested=""):
    if int(account_id or 0) <= 0:
        return ""
    binding = get_bound_identity(int(account_id)) or {}
    uid = str(binding.get("dingtalk_user_id") or "").strip()
    requested = str(requested or "").strip()
    return uid if not requested or requested == uid else ""


def _account_status(store, account, uid):
    targets = store.list_targets(enabled_only=True, account_id=account)
    service = _service
    handler = service._handler if service else None
    return {
        "running": bool(targets and service and service.is_running),
        "streamConnected": bool(targets and service and service.stream_connected),
        "reconnectCount": service._reconnect_count if targets and service else 0,
        "lastEventAt": service._last_event_at if targets and service else 0.0,
        "targets": targets,
        "targetCount": len(targets),
        "activeTaskCount": handler.active_task_count(uid) if targets and handler else 0,
        "lastError": service._last_error if targets and service else "",
    }


def restore_approval_monitor(session):
    from ding_talk_class.ding_talk_approval_notifier import register_session
    account = session.account_id
    uid = _bound_user(account)
    if not uid:
        return
    register_session(session)
    store = get_event_store()
    if uid in {t["userId"] for t in store.list_targets(enabled_only=True, account_id=account)}:
        _get_or_create_service(store).start()
        _start_reconcile_support()
        _schedule_account_reconcile(account, uid, "connect")


def start_approval_monitor(
    account_id: int,
    user_id: str,
    user_name: str = "",
) -> dict[str, Any]:
    """登记 App 账号与钉钉 userId 的映射，并确保后台监控运行。"""
    uid = _bound_user(account_id, user_id)
    if not uid:
        return {"success": False, "error": "只能监控当前登录绑定的钉钉账号，请检查登录绑定。"}

    if not DINGTALK_CLIENT_ID or not DINGTALK_CLIENT_SECRET:
        return {
            "success": False,
            "error": (
                "钉钉应用未配置：请检查 .env 中的 "
                "DINGTALK_CLIENT_ID / DINGTALK_CLIENT_SECRET"
            ),
        }

    store = get_event_store()
    account = max(0, int(account_id or 0))

    binding = get_bound_identity(account) or {}
    store.upsert_target(account, uid, binding.get("user_name") or uid)
    service = _get_or_create_service(store)
    was_running = service.is_running

    service.start()
    _start_reconcile_support()
    _schedule_account_reconcile(account, uid, "monitor_started")

    return {
        "success": True,
        "alreadyRunning": was_running,
        "accountId": account,
        "userId": uid,
        "monitor": _account_status(store, account, uid),
        "storage": str(store.db_path),
        "message": (
            "钉钉审批监控已在后台运行，监控目标已保存；"
            "收到的新待审批任务（start 事件）会写入事件库并实时推送到 App，"
            "也可通过 dingtalk_list_approval_events 查询历史事件。"
        ),
    }


def stop_approval_monitor(account_id: int, user_id: str = "") -> dict[str, Any]:
    """停止某个映射的后续采集，保留映射和历史数据。"""
    uid = _bound_user(account_id, user_id)
    if not uid:
        return {"success": False, "error": "只能监控当前登录绑定的钉钉账号，请检查登录绑定。"}

    store = get_event_store()
    account = max(0, int(account_id or 0))
    store.disable_target(account, uid)

    monitor_status = _account_status(store, account, uid)

    return {
        "success": True,
        "accountId": account,
        "userId": uid,
        "monitor": monitor_status,
        "message": "已停止该映射的后续采集；历史资料仍保留在事件库中。",
    }


def _format_target_tasks(
    detail: dict[str, Any],
    staff_id: str,
) -> list[dict[str, Any]]:
    tasks = detail.get("tasks") or []
    result: list[dict[str, Any]] = []

    for task in tasks:
        if not isinstance(task, dict):
            continue

        if str(task.get("userId") or "") != staff_id:
            continue

        task_status = str(task.get("status") or "")
        task_result = str(task.get("result") or "")

        result.append({
            "taskId": task.get("taskId") or "",
            "userId": task.get("userId") or "",
            "status": task_status,
            "statusLabel": TASK_STATUS_NAMES.get(
                task_status,
                task_status or "",
            ),
            "result": task_result,
            "resultLabel": RESULT_NAMES.get(
                task_result,
                task_result or "",
            ),
            "createTime": task.get("createTime") or "",
            "finishTime": task.get("finishTime") or "",
            "pcUrl": task.get("pcUrl") or "",
        })

    return result


def format_event_for_tool(
    event: dict[str, Any],
    staff_name: str = "",
    include_raw: bool = False,
) -> dict[str, Any]:
    """把事件记录格式化为聊天工具返回值，字段覆盖原脚本输出内容。"""
    staff_id = str(event.get("staff_id") or "")
    change_type = str(event.get("change_type") or "")
    payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}
    detail = event.get("detail") if isinstance(event.get("detail"), dict) else None
    detail_error = str(event.get("detail_error") or "")
    is_new_task = event.get("is_new_task")

    event_result = str(payload.get("result") or "")

    item: dict[str, Any] = {
        "eventId": event.get("event_id") or "",
        "staffId": staff_id,
        "staffName": staff_name or staff_id,
        "changeType": change_type,
        "changeLabel": change_type_label(change_type, is_new_task),
        "title": event.get("title") or "",
        "processInstanceId": event.get("process_instance_id") or "",
        "taskId": event.get("task_id") or "",
        "processCode": event.get("process_code") or "",
        "createTime": format_timestamp(payload.get("createTime")),
        "finishTime": format_timestamp(payload.get("finishTime")),
        "eventResult": RESULT_NAMES.get(event_result, event_result or ""),
        "remark": payload.get("remark") or "",
        "receivedAt": format_timestamp(event.get("received_at")),
        "activeTaskCount": int(event.get("active_task_count") or 0),
        "isNewTask": is_new_task,
    }

    if detail is not None:
        status = str(detail.get("status") or "")
        result = str(detail.get("result") or "")

        form_values: list[dict[str, Any]] = []

        for component in detail.get("formComponentValues") or []:
            if not isinstance(component, dict):
                continue

            entry = {
                "name": component.get("name") or "",
                "componentType": component.get("componentType") or "",
                "value": component.get("value"),
            }

            if "extValue" in component:
                entry["extValue"] = component.get("extValue")

            form_values.append(entry)

        item["detail"] = {
            "title": detail.get("title") or item["title"],
            "status": status,
            "statusLabel": INSTANCE_STATUS_NAMES.get(
                status,
                status or "",
            ),
            "result": result,
            "resultLabel": RESULT_NAMES.get(result, result or ""),
            "originatorUserId": detail.get("originatorUserId") or "",
            "originatorDeptName": detail.get("originatorDeptName") or "",
            "createTime": detail.get("createTime") or "",
            "finishTime": detail.get("finishTime") or "",
            "formComponentValues": form_values,
            "tasks": _format_target_tasks(detail, staff_id),
        }

        if detail.get("title"):
            item["title"] = detail.get("title") or item["title"]
    elif detail_error:
        item["detailError"] = detail_error
    else:
        item["detailPending"] = True

    if include_raw:
        item["rawEvent"] = payload

        if detail is not None:
            item["rawDetail"] = detail

    return item


def list_approval_events(
    account_id: int,
    user_id: str = "",
    limit: int = 10,
    hours: int = 24,
    include_raw: bool = False,
) -> dict[str, Any]:
    """查询某个 App 账号已保存的审批事件资料。

    account_id > 0 时按该 App 账号的钉钉映射过滤；account_id=0 时按
    显式 user_id 查询。hours <= 0 表示不限制时间；limit 最大 100。
    """
    try:
        limit_value = int(limit or 0)
        hours_value = int(hours if hours is not None else 24)
        account = max(0, int(account_id or 0))
    except (TypeError, ValueError):
        return {
            "success": False,
            "error": "account_id、limit 和 hours 必须是整数",
        }

    uid = _bound_user(account_id, user_id)
    if not uid:
        return {"success": False, "error": "只能监控当前登录绑定的钉钉账号，请检查登录绑定。"}

    if limit_value <= 0:
        limit_value = 10

    limit_value = min(limit_value, 100)

    if hours_value < 0:
        hours_value = 0

    since = (
        time.time() - hours_value * 3600
        if hours_value > 0
        else None
    )

    try:
        store = get_event_store()

        events = store.list_events_for_account(
            account, staff_id=uid, limit=limit_value, since=since,
        )
    except Exception as exc:
        logger.exception("查询钉钉审批事件失败")
        return {
            "success": False,
            "error": f"查询钉钉审批事件失败：{exc}",
        }

    staff_name = store.target_name(account, uid)

    items = [
        format_event_for_tool(
            event,
            staff_name=staff_name,
            include_raw=bool(include_raw),
        )
        for event in events
    ]

    monitor = _account_status(store, account, uid)

    return {
        "success": True,
        "count": len(items),
        "items": items,
        "scope": {
            "accountId": account,
            "userId": uid,
            "staffName": staff_name or uid,
            "hours": hours_value,
            "limit": limit_value,
        },
        "monitor": monitor,
        "storage": str(store.db_path),
        "note": (
            "仅包含监控开启后收到的事件；如果 monitor.running=false，"
            "请先调用 dingtalk_start_approval_monitor 开启监听。"
            "历史待办仍可用 dingtalk_list_pending_approvals 查询。"
        ),
    }
