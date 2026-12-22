"""只读查询当前账号需要行动的工单，不创建数据库、附件目录或新工单。"""

from contextlib import closing
import sqlite3
from work_order_class.work_order_service import (
    default_db_path,
    STATUS_PENDING,
    STATUS_IN_PROGRESS,
    STATUS_COMPLETED,
)


def list_orders(account_id, status):
    path = default_db_path().resolve()
    if not path.exists():
        raise FileNotFoundError("工单库尚未初始化")
    result = []
    with closing(
        sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=4)
    ) as conn:
        rows = conn.execute(
            """
            SELECT id,title,priority,status,creator_account_id,assignee_account_id,updated_at
            FROM work_orders WHERE (creator_account_id=? OR assignee_account_id=?)
              AND status IN (?,?,?) ORDER BY updated_at DESC,id
        """,
            (
                account_id,
                account_id,
                STATUS_PENDING,
                STATUS_IN_PROGRESS,
                STATUS_COMPLETED,
            ),
        )
        for oid, title, priority, state, creator, assignee, updated in rows:
            if assignee == account_id and state in (STATUS_PENDING, STATUS_IN_PROGRESS):
                category = "待接收" if state == STATUS_PENDING else "待完成"
            elif creator == account_id and state == STATUS_COMPLETED:
                category = "待验收"
            elif (
                creator == account_id
                and assignee != account_id
                and state in (STATUS_PENDING, STATUS_IN_PROGRESS)
            ):
                category = "跟进中"
            else:
                continue
            if status == "pending" and category == "跟进中":
                continue
            if status == "following" and category != "跟进中":
                continue
            result.append(
                dict(
                    source="work_order",
                    workOrderId=oid,
                    title=title,
                    status=state,
                    category=category,
                    priority=priority,
                    updatedAt=updated,
                )
            )
    return result
