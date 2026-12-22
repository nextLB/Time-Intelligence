"""App 内部工单服务（当前使用独立 SQLite 存储）。

第一版范围：工单创建、附件、负责人分配、状态更新、处理记录。
不包含审批流和部门/级别权限；临时可见范围仅限创建人和负责人。
数据库访问集中在本模块，后续可替换为 PostgreSQL 实现。
"""

from __future__ import annotations

import hashlib
import logging
import shutil
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from config import ACCOUNT_DB_PATH, DATASETS_ROOT


logger = logging.getLogger("agent_engine")

STATUS_PENDING = "待处理"
STATUS_IN_PROGRESS = "处理中"
STATUS_COMPLETED = "已完成"
STATUS_CLOSED = "已关闭"
STATUSES = (STATUS_PENDING, STATUS_IN_PROGRESS, STATUS_COMPLETED, STATUS_CLOSED)
PRIORITIES = ("低", "一般", "高", "紧急")


def default_db_path() -> Path:
    return DATASETS_ROOT / "WorkOrders" / "work_orders.db"


def default_files_root() -> Path:
    return DATASETS_ROOT / "WorkOrders" / "files"


class WorkOrderError(Exception):
    """可以直接返回给用户看的工单业务错误。"""


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


# 客户端协议和模型工具共用的工单服务，负责持久化、附件存储和状态流转。
# 对外读取详情应使用带账号校验的入口，不能仅凭工单编号授予访问权。
class WorkOrderService:
    """工单存储与业务操作。"""

    def __init__(
        self,
        db_path: Path | str | None = None,
        files_root: Path | str | None = None,
        accounts_db_path: Path | str | None = None,
    ):
        self.db_path = Path(db_path) if db_path else default_db_path()
        self.files_root = Path(files_root) if files_root else default_files_root()
        self.accounts_db_path = (
            Path(accounts_db_path) if accounts_db_path else Path(ACCOUNT_DB_PATH)
        )
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.files_root.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(
            str(self.db_path),
            check_same_thread=False,
            timeout=10,
        )
        self._conn.row_factory = sqlite3.Row

        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS work_orders (
                    id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    description TEXT NOT NULL DEFAULT '',
                    priority TEXT NOT NULL DEFAULT '一般',
                    status TEXT NOT NULL DEFAULT '待处理',
                    creator_account_id INTEGER NOT NULL,
                    assignee_account_id INTEGER NOT NULL,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    completed_at REAL
                );
                CREATE INDEX IF NOT EXISTS idx_work_orders_creator
                    ON work_orders (creator_account_id, updated_at DESC);
                CREATE INDEX IF NOT EXISTS idx_work_orders_assignee
                    ON work_orders (assignee_account_id, updated_at DESC);

                CREATE TABLE IF NOT EXISTS work_order_attachments (
                    id TEXT PRIMARY KEY,
                    work_order_id TEXT NOT NULL,
                    original_name TEXT NOT NULL,
                    stored_name TEXT NOT NULL,
                    stored_path TEXT NOT NULL,
                    size INTEGER NOT NULL DEFAULT 0,
                    sha256 TEXT NOT NULL DEFAULT '',
                    mime TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_work_order_attachments_order
                    ON work_order_attachments (work_order_id);

                CREATE TABLE IF NOT EXISTS work_order_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    work_order_id TEXT NOT NULL,
                    actor_account_id INTEGER NOT NULL,
                    event_type TEXT NOT NULL,
                    old_status TEXT,
                    new_status TEXT,
                    note TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_work_order_events_order
                    ON work_order_events (work_order_id, created_at);
                """
            )
            self._conn.commit()

    # -------------------- 账号 --------------------

    def list_accounts(self) -> list[dict[str, Any]]:
        """返回可以指定为负责人的 App 账号（只读账号库）。"""
        try:
            conn = sqlite3.connect(
                "file:" + str(self.accounts_db_path) + "?mode=ro",
                uri=True,
                timeout=5,
            )
            conn.row_factory = sqlite3.Row
            try:
                rows = conn.execute(
                    """
                    SELECT id, username, email, dingtalk_user_id, dingtalk_dept_id
                    FROM accounts ORDER BY id
                    """
                ).fetchall()
            finally:
                conn.close()
        except sqlite3.Error:
            logger.exception("读取工单负责人账号列表失败")
            return []

        try:
            from ding_talk_class.dingtalk_oauth import list_bound_identities

            bound_identities = list_bound_identities()
        except Exception:
            logger.exception("读取已验证的钉钉绑定失败")
            bound_identities = {}

        return [
            {
                "accountId": int(row["id"]),
                "username": str(row["username"] or ""),
                "email": str(row["email"] or ""),
                # 只暴露通过“钉钉登录绑定”验证过的 userId，不再使用手填值。
                "dingtalkUserId": str(
                    (bound_identities.get(int(row["id"])) or {}).get(
                        "dingtalk_user_id"
                    )
                    or ""
                ),
                "dingtalkDeptId": int(row["dingtalk_dept_id"] or 0),
            }
            for row in rows
        ]

    def find_account(self, account_id: int) -> dict[str, Any] | None:
        for item in self.list_accounts():
            if item["accountId"] == int(account_id):
                return item
        return None

    def resolve_account_id(
        self,
        account_id: int = 0,
        username: str = "",
    ) -> int:
        if account_id and int(account_id) > 0:
            return int(account_id)

        wanted = str(username or "").strip()
        if not wanted:
            return 0

        for item in self.list_accounts():
            if item["username"].casefold() == wanted.casefold():
                return int(item["accountId"])
        return 0

    # -------------------- 行数据转换 --------------------

    @staticmethod
    def _attachment_from_row(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "attachmentId": str(row["id"]),
            "name": str(row["original_name"]),
            "storedName": str(row["stored_name"]),
            "size": int(row["size"] or 0),
            "mime": str(row["mime"] or ""),
            "sha256": str(row["sha256"] or ""),
            "createdAt": float(row["created_at"]),
        }

    def _row_to_order(
        self,
        row: sqlite3.Row,
        *,
        with_children: bool = False,
    ) -> dict[str, Any]:
        account_names = {
            item["accountId"]: item["username"] for item in self.list_accounts()
        }
        order: dict[str, Any] = {
            "id": str(row["id"]),
            "title": str(row["title"]),
            "description": str(row["description"] or ""),
            "priority": str(row["priority"]),
            "status": str(row["status"]),
            "creatorAccountId": int(row["creator_account_id"]),
            "creatorName": account_names.get(
                int(row["creator_account_id"]), ""
            ),
            "assigneeAccountId": int(row["assignee_account_id"]),
            "assigneeName": account_names.get(
                int(row["assignee_account_id"]), ""
            ),
            "createdAt": float(row["created_at"]),
            "updatedAt": float(row["updated_at"]),
            "completedAt": (
                None
                if row["completed_at"] is None
                else float(row["completed_at"])
            ),
        }

        if not with_children:
            return order

        with self._lock:
            attachments = self._conn.execute(
                """
                SELECT * FROM work_order_attachments
                WHERE work_order_id = ? ORDER BY created_at, rowid
                """,
                (order["id"],),
            ).fetchall()
            events = self._conn.execute(
                """
                SELECT * FROM work_order_events
                WHERE work_order_id = ? ORDER BY created_at, id
                """,
                (order["id"],),
            ).fetchall()

        order["attachments"] = [
            self._attachment_from_row(row) for row in attachments
        ]
        order["events"] = [
            {
                "eventId": int(row["id"]),
                "actorAccountId": int(row["actor_account_id"]),
                "actorName": account_names.get(
                    int(row["actor_account_id"]), ""
                ),
                "eventType": str(row["event_type"]),
                "oldStatus": row["old_status"],
                "newStatus": row["new_status"],
                "note": str(row["note"] or ""),
                "createdAt": float(row["created_at"]),
            }
            for row in events
        ]
        return order

    def get_work_order(self, work_order_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM work_orders WHERE id = ?",
                (str(work_order_id),),
            ).fetchone()
        if row is None:
            return None
        return self._row_to_order(row, with_children=True)

    # 校验当前账号是否为创建人或负责人。详情展示和附件下载都需要检查工单归属。
    def get_work_order_for_account(
        self,
        work_order_id: str,
        account_id: int,
    ) -> dict[str, Any]:
        order = self.get_work_order(work_order_id)
        if order is None:
            raise WorkOrderError("工单不存在")
        if int(account_id) not in (
            order["creatorAccountId"],
            order["assigneeAccountId"],
        ):
            raise WorkOrderError("无权查看该工单")
        return order

    def list_work_orders(
        self,
        account_id: int,
        status: str = "",
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit or 20), 100))
        clauses = ["(creator_account_id = ? OR assignee_account_id = ?)"]
        params: list[Any] = [int(account_id), int(account_id)]
        if status:
            clauses.append("status = ?")
            params.append(str(status))
        sql = (
            "SELECT * FROM work_orders WHERE "
            + " AND ".join(clauses)
            + " ORDER BY updated_at DESC, rowid DESC LIMIT ?"
        )
        params.append(limit)
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [self._row_to_order(row) for row in rows]

    # -------------------- 创建 / 更新 --------------------

    # 工单记录、附件索引和操作历史通过数据库事务保存。
    # 文件复制不受 SQLite 回滚保护，因此异常路径还需要清理本次创建的附件目录。
    def create_work_order(
        self,
        *,
        creator_account_id: int,
        assignee_account_id: int = 0,
        assignee_username: str = "",
        title: str,
        description: str = "",
        priority: str = "一般",
        attachments: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        title = str(title or "").strip()
        description = str(description or "").strip()
        priority = str(priority or "一般").strip() or "一般"

        if not title:
            raise WorkOrderError("工单标题不能为空")
        if len(title) > 200:
            raise WorkOrderError("工单标题最多 200 个字符")
        if len(description) > 5000:
            raise WorkOrderError("工单说明最多 5000 个字符")
        if priority not in PRIORITIES:
            raise WorkOrderError("优先级只能是：" + "、".join(PRIORITIES))

        creator_account_id = int(creator_account_id or 0)
        assignee_id = self.resolve_account_id(
            assignee_account_id, assignee_username
        )
        if creator_account_id <= 0:
            raise WorkOrderError("缺少当前 App 账号")
        if self.find_account(creator_account_id) is None:
            raise WorkOrderError("当前 App 账号不存在")
        if assignee_id <= 0 or self.find_account(assignee_id) is None:
            raise WorkOrderError("负责人不存在；请先指定有效的 App 账号 ID")

        now = time.time()
        work_order_id = (
            "WO-"
            + time.strftime("%Y%m%d%H%M%S")
            + "-"
            + uuid.uuid4().hex[:6]
        )
        dest_dir = self.files_root / work_order_id
        copied: list[dict[str, Any]] = []

        try:
            for item in attachments or []:
                if not isinstance(item, dict):
                    raise WorkOrderError("附件格式不正确")
                source = Path(str(item.get("path") or ""))
                if not source.is_file():
                    raise WorkOrderError(f"附件不存在：{source.name}")
                original_name = str(
                    item.get("original_name") or source.name
                ).strip() or source.name
                attachment_id = "ATT-" + uuid.uuid4().hex[:12]
                stored_name = attachment_id + source.suffix.lower()
                dest_dir.mkdir(parents=True, exist_ok=True)
                dest = dest_dir / stored_name
                shutil.copy2(source, dest)
                copied.append(
                    {
                        "id": attachment_id,
                        "original_name": original_name,
                        "stored_name": stored_name,
                        "stored_path": (
                            Path(work_order_id) / stored_name
                        ).as_posix(),
                        "size": dest.stat().st_size,
                        "sha256": _sha256_file(dest),
                        "mime": str(item.get("mime") or ""),
                        "created_at": time.time(),
                    }
                )

            with self._lock:
                try:
                    self._conn.execute("BEGIN")
                    self._conn.execute(
                        """
                        INSERT INTO work_orders (
                            id, title, description, priority, status,
                            creator_account_id, assignee_account_id,
                            created_at, updated_at, completed_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)
                        """,
                        (
                            work_order_id,
                            title,
                            description,
                            priority,
                            STATUS_PENDING,
                            creator_account_id,
                            assignee_id,
                            now,
                            now,
                        ),
                    )
                    for row in copied:
                        self._conn.execute(
                            """
                            INSERT INTO work_order_attachments (
                                id, work_order_id, original_name,
                                stored_name, stored_path, size, sha256,
                                mime, created_at
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                row["id"],
                                work_order_id,
                                row["original_name"],
                                row["stored_name"],
                                row["stored_path"],
                                row["size"],
                                row["sha256"],
                                row["mime"],
                                row["created_at"],
                            ),
                        )
                    self._conn.execute(
                        """
                        INSERT INTO work_order_events (
                            work_order_id, actor_account_id, event_type,
                            old_status, new_status, note, created_at
                        ) VALUES (?, ?, 'created', NULL, ?, '', ?)
                        """,
                        (
                            work_order_id,
                            creator_account_id,
                            STATUS_PENDING,
                            now,
                        ),
                    )
                    self._conn.commit()
                except Exception:
                    self._conn.rollback()
                    raise
        except Exception:
            if dest_dir.exists():
                shutil.rmtree(dest_dir, ignore_errors=True)
            raise

        order = self.get_work_order(work_order_id)
        if order is None:
            raise WorkOrderError("工单创建后读取失败")
        return order

    def update_status(
        self,
        work_order_id: str,
        *,
        actor_account_id: int,
        new_status: str,
        note: str = "",
    ) -> dict[str, Any]:
        new_status = str(new_status or "").strip()
        if new_status not in STATUSES:
            raise WorkOrderError("工单状态不正确")

        order = self.get_work_order(work_order_id)
        if order is None:
            raise WorkOrderError("工单不存在")

        actor = int(actor_account_id or 0)
        creator = order["creatorAccountId"]
        assignee = order["assigneeAccountId"]
        if actor not in (creator, assignee):
            raise WorkOrderError("无权更新该工单")

        old = order["status"]
        # 每项依次表示原状态、目标状态和操作角色。创建人可提前关闭工单，也可在完成后验收关闭。
        allowed = {
            (STATUS_PENDING, STATUS_IN_PROGRESS, "assignee"),
            (STATUS_PENDING, STATUS_CLOSED, "creator"),
            (STATUS_IN_PROGRESS, STATUS_COMPLETED, "assignee"),
            (STATUS_IN_PROGRESS, STATUS_CLOSED, "creator"),
            (STATUS_COMPLETED, STATUS_CLOSED, "creator"),
        }
        if new_status == old:
            raise WorkOrderError("工单已经是该状态")

        role = None
        # 状态转换必须同时满足流程规则和操作者角色，能查看工单并不代表可以执行任意操作。
        if (old, new_status, "assignee") in allowed and actor == assignee:
            role = "assignee"
        if (old, new_status, "creator") in allowed and actor == creator:
            role = "creator"
        if role is None:
            raise WorkOrderError("当前状态不允许这样变更，或当前账号没有权限")

        now = time.time()
        with self._lock:
            self._conn.execute("BEGIN")
            try:
                self._conn.execute(
                    """
                    UPDATE work_orders
                    SET status = ?, updated_at = ?, completed_at = ?
                    WHERE id = ?
                    """,
                    (
                        new_status,
                        now,
                        now if new_status in (STATUS_COMPLETED, STATUS_CLOSED) else None,
                        work_order_id,
                    ),
                )
                self._conn.execute(
                    """
                    INSERT INTO work_order_events (
                        work_order_id, actor_account_id, event_type,
                        old_status, new_status, note, created_at
                    ) VALUES (?, ?, 'status_changed', ?, ?, ?, ?)
                    """,
                    (
                        work_order_id,
                        actor,
                        old,
                        new_status,
                        str(note or "").strip(),
                        now,
                    ),
                )
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise

        result = self.get_work_order(work_order_id)
        if result is None:
            raise WorkOrderError("工单状态更新后读取失败")
        return result

    # 此方法只定位附件并检查路径范围，不接收账号参数。调用方须先校验工单访问权限。
    def resolve_attachment_path(
        self,
        work_order_id: str,
        attachment_id: str,
    ) -> Path:
        """返回库中记录对应的磁盘路径（供后续 App 下载使用）。"""
        with self._lock:
            row = self._conn.execute(
                """
                SELECT stored_name FROM work_order_attachments
                WHERE work_order_id = ? AND id = ?
                """,
                (str(work_order_id), str(attachment_id)),
            ).fetchone()
        if row is None:
            raise WorkOrderError("附件不存在")
        base = self.files_root.resolve()
        resolved = (
            self.files_root
            / str(work_order_id)
            / str(row["stored_name"])
        ).resolve()
        if base not in resolved.parents:
            raise WorkOrderError("附件路径非法")
        if not resolved.is_file():
            raise WorkOrderError("附件文件不存在")
        return resolved

    def close(self) -> None:
        with self._lock:
            try:
                self._conn.close()
            except sqlite3.Error:
                pass


_service: WorkOrderService | None = None
_service_lock = threading.Lock()


def get_work_order_service() -> WorkOrderService:
    global _service
    if _service is None:
        with _service_lock:
            if _service is None:
                _service = WorkOrderService()
    return _service
