"""只读查询当前账号需要行动的工单，不创建数据库、附件目录或新工单。"""

from contextlib import closing
import sqlite3
from monitor_class.work_order.work_order_service import (
    default_db_path,
    STATUS_PENDING,
    STATUS_IN_PROGRESS,
    STATUS_COMPLETED,
)


# 输入为会话校验后的本地账号 ID 和状态筛选条件，返回统一格式的工单列表。
# 库不存在时抛出 FileNotFoundError，由汇总层标记来源不可用，不能当作没有工单。
def list_orders(account_id, status):
    path = default_db_path().resolve()
    if not path.exists():
        raise FileNotFoundError("工单库尚未初始化")
    result = []
    # 用只读连接绕开工单服务的初始化建表逻辑。closing 保证读取结束后释放文件句柄。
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
            # 按当前需要操作的人分类。负责人接收和处理，创建人验收。派给他人且尚未完成的只算跟进。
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
