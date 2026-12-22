"""离线回归：不使用真实账号、不访问钉钉，工单只从临时数据库读取。"""

import asyncio
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
import logging
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "Agent_Harness" / "Agent"))
from task_class import task_service as svc
from task_class.approval_provider import ApprovalProvider
from task_class import work_order_provider as orders
from tool_runtime import current_session
from tools import create_default_registry
from user_session import UserSession
from ding_talk_class import ding_talk_mcp_tools as api
from ding_talk_class import dingtalk_oauth as oauth
import dingtalk_tools


def session(aid):
    s = UserSession.__new__(UserSession)
    s.account_id = aid
    s.account = {"account_id": aid}
    s.alive = True
    s.tools = create_default_registry()
    return s


class Tasks(unittest.TestCase):
    def setUp(self):
        self.enterContext(
            patch.object(logging.getLogger("agent_engine"), "disabled", True)
        )
        self.me = session(1)
        self.second = session(2)
        self.ids = {1: "mine", 2: "foreign"}

        def binding(aid):
            return {"dingtalk_user_id": self.ids[aid]} if aid in self.ids else None

        self.enterContext(patch.object(oauth, "get_bound_identity", binding))
        self.enterContext(patch.object(svc, "get_bound_identity", binding))
        folder = self.enterContext(tempfile.TemporaryDirectory())
        path = Path(folder) / "test.db"
        self.enterContext(patch.object(orders, "default_db_path", lambda: path))
        self.db = sqlite3.connect(path)
        self.addCleanup(self.db.close)
        self.db.execute(
            "CREATE TABLE work_orders(id TEXT,title TEXT,priority TEXT,status TEXT,creator_account_id INTEGER,assignee_account_id INTEGER,updated_at REAL)"
        )
        self.db.executemany(
            "INSERT INTO work_orders VALUES (?,?,?, ?,?,?,0)",
            [
                (str(i), "标题", "高", state, c, a)
                for i, (state, c, a) in enumerate(
                    [
                        ("待处理", 2, 1),
                        ("处理中", 1, 1),
                        ("已完成", 1, 2),
                        ("已关闭", 2, 1),
                        ("处理中", 1, 2),
                        ("已完成", 2, 1),
                        ("待处理", 3, 2),
                    ]
                )
            ],
        )
        self.db.commit()
        self.enterContext(patch.object(dingtalk_tools, "DINGTALK_CLIENT_ID", "fake"))
        self.enterContext(
            patch.object(dingtalk_tools, "DINGTALK_CLIENT_SECRET", "fake")
        )
        self.enterContext(patch.object(dingtalk_tools, "_prepare_env"))
        self.enterContext(patch.object(api, "get_access_token", return_value="fake"))
        self.calls = []
        self.fail = False
        self.cycle = False
        self.expected = 23
        self.enterContext(patch.object(ApprovalProvider, "request", self.fake))

    async def fake(self, method, path, **params):
        self.calls.append(path)
        if path.endswith("numbers"):
            self.assertEqual(params["params"]["userId"], "mine")
            return self.expected
        if path.endswith("templates"):
            page = params["params"]["nextToken"]
            return dict(
                processList=[
                    {"processCode": str(i)}
                    for i in (range(50) if not page else range(50, 76))
                ],
                nextToken=1 if not page or self.cycle else 0,
            )
        if path.endswith("query"):
            data = params["json"]
            if self.fail and data["processCode"] == "4":
                raise OSError()
            if data["processCode"] != "75":
                return {"list": []}
            if not data["nextToken"]:
                return {"list": ["x"], "nextToken": 2}
            return {"list": ["x", "y"]}
        self.assertTrue(path.endswith("processInstances"))
        iid = params["params"]["processInstanceId"]
        return {
            "title": "测试",
            "tasks": [
                dict(userId="mine", status="RUNNING", taskId=i)
                for i in (range(1, 23) if iid == "x" else [23])
            ]
            + [
                dict(userId="foreign", status="RUNNING", taskId=24),
                dict(userId="mine", status="COMPLETED", taskId=25),
            ],
        }

    def ask(self, name="list_my_tasks", **kwargs):
        return json.loads(self.me._invoke_local_tool(name, kwargs))

    def test_all_and_pagination(self):
        r = self.ask()
        self.assertTrue(r["complete"])
        self.assertEqual(r["total"], 26)
        self.assertEqual(r["coverage"]["approval"]["visitedTemplates"], 76)
        self.assertEqual(r["returned"], 20)
        self.assertEqual(
            r["summary"], {"待审批": 23, "待接收": 1, "待完成": 1, "待验收": 1}
        )
        n = len(self.calls)
        other = json.loads(
            self.second._invoke_local_tool(
                "list_my_tasks", {"cursor": r["next_cursor"]}
            )
        )
        self.assertFalse(other["success"])
        page = self.ask(cursor=r["next_cursor"])
        self.assertEqual(len(self.calls), n)
        self.assertEqual(page["returned"], 6)
        self.assertFalse(page["has_more"])
        self.assertEqual(
            {
                x["actionerUserId"]
                for x in r["items"] + page["items"]
                if x["source"] == "approval"
            },
            {"mine"},
        )

    def test_legacy(self):
        name = "dingtalk_list_pending_approvals"
        r = self.ask(name)
        self.assertTrue(r["complete"])
        self.assertEqual(r["count"], 23)
        self.assertEqual(self.ask(name, cursor=r["next_cursor"])["returned"], 3)
        self.calls.clear()
        self.assertEqual(
            self.ask(name, process_codes=["75", "75"], days=1)["count"], 23
        )
        self.assertFalse(any(x.endswith("templates") for x in self.calls))
        self.assertFalse(self.ask(name, user_id="foreign")["success"])
        self.assertFalse(
            json.loads(
                dingtalk_tools.dingtalk_list_pending_approvals.invoke(
                    {"user_id": "foreign"}
                )
            )["success"]
        )

    def test_partial_and_cycle(self):
        self.fail = True
        r = self.ask()
        self.assertFalse(r["complete"])
        self.assertEqual(r["total"], 26)
        self.fail = False
        self.cycle = True
        self.assertFalse(self.ask()["complete"])
        self.cycle = False
        self.expected = 30
        self.assertFalse(self.ask()["complete"])

    def test_ownership(self):
        self.assertEqual(
            self.ask(source="work_order", status="following")["items"][0][
                "workOrderId"
            ],
            "4",
        )
        self.assertEqual(self.ask(source="work_order", status="all")["total"], 4)
        self.assertFalse(json.loads(svc.list_my_tasks.invoke({}))["success"])
        self.ids.clear()
        r = self.ask()
        self.assertTrue(r["partial"])
        self.assertEqual(r["total"], 3)
        self.assertFalse(self.calls)
        self.me.alive = False
        self.assertFalse(self.ask()["success"])

    def test_rebinding(self):
        result = self.ask()
        self.ids[1] = "changed"
        self.assertFalse(self.ask(cursor=result["next_cursor"])["success"])

        def changed(*args):
            self.ids.pop(1)
            return [], {"success": True, "complete": True}

        with patch.object(svc, "collect_approvals", changed):
            self.assertFalse(self.ask()["success"])

    def test_window_and_reassignment(self):
        self.expected = 30
        result = self.ask("dingtalk_list_pending_approvals")
        self.assertEqual(result["scope"]["days"], 120)
        self.assertFalse(result["complete"])
        result = self.ask("dingtalk_list_pending_approvals", days=1)
        self.assertEqual(result["scope"]["days"], 1)
        self.assertTrue(result["complete"])
        r = self.ask(source="work_order", limit=1)
        self.db.execute("UPDATE work_orders SET assignee_account_id=3 WHERE id='0'")
        self.db.commit()
        self.assertFalse(self.ask(cursor=r["next_cursor"])["success"])

    def test_direct_access(self):
        self.assertFalse(
            asyncio.run(api.dingtalk_list_pending_approvals("foreign", ["75"]))[
                "success"
            ]
        )
        token = current_session.set(self.me)
        try:
            rejected = asyncio.run(
                api.dingtalk_list_pending_approvals("foreign", ["75"])
            )
            self.assertFalse(rejected["success"])
            self.assertFalse(self.calls)
            result = asyncio.run(api.dingtalk_list_pending_approvals("", ["75"], 1))
            self.assertEqual(result["count"], 23)
            self.assertTrue(all(i["actionerUserId"] == "mine" for i in result["items"]))
        finally:
            current_session.reset(token)

    def test_missing_order_db(self):
        with patch.object(
            orders, "default_db_path", lambda: Path("missing-task-db.invalid")
        ):
            r = self.ask()
            self.assertFalse(r["complete"])
            self.assertEqual(r["total"], 23)

    def test_many_orders(self):
        self.db.executemany(
            "INSERT INTO work_orders VALUES (?, '工单','高','待处理',2,1,0)",
            [(str(i),) for i in range(10, 140)],
        )
        self.db.commit()
        r = self.ask(source="work_order", limit=100)
        self.assertEqual(r["total"], 133)
        self.assertEqual(self.ask(cursor=r["next_cursor"])["returned"], 33)

    def test_deadline_and_errors(self):
        async def slow(*a, **kw):
            await asyncio.sleep(5)

        with (
            patch.object(ApprovalProvider, "request", slow),
            patch.object(dingtalk_tools, "DINGTALK_QUERY_TIMEOUT", 5),
        ):
            r = self.ask()
            self.assertEqual(r["total"], 3)
            self.assertFalse(r["complete"])
        self.assertFalse(self.ask(limit=101)["success"])
        self.assertFalse(
            self.ask("dingtalk_list_pending_approvals", days=121)["success"]
        )


if __name__ == "__main__":
    unittest.main()
