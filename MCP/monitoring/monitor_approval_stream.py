from __future__ import annotations

import asyncio
import json
import logging
import time
from collections import deque
from datetime import datetime
from typing import Any

import dingtalk_stream
import httpx
from dingtalk_stream import AckMessage


# ==================== 配置区 ====================

DINGTALK_CLIENT_ID = "dingwhe0uqdkqbozi33g"
DINGTALK_CLIENT_SECRET = "Jb62fhFXPku0BHzj7e6s_U5oN7dSQfqcPULtq8i-2awi5NVzedjlZVSDB4U_yq6O"


# 被监控的审批人 userId
# 只有事件中的 staffId 与它一致，程序才输出提醒
TARGET_USER_ID = "025861424151672834"

# 仅用于终端显示，不影响过滤
TARGET_USER_NAME = "刘博"

# 是否输出钉钉推送的原始事件，第一次调试建议开启
PRINT_RAW_EVENT = True

DINGTALK_API_BASE = "https://api.dingtalk.com"


# ==================== 显示辅助函数 ====================

def print_line(char: str = "=") -> None:
    print(char * 72, flush=True)


def format_timestamp(timestamp: Any) -> str:
    """将毫秒时间戳转换为本地时间。"""
    if timestamp in (None, ""):
        return "无"

    try:
        timestamp = int(timestamp)

        # 兼容秒级和毫秒级时间戳
        if timestamp < 10_000_000_000:
            timestamp *= 1000

        return datetime.fromtimestamp(
            timestamp / 1000
        ).strftime("%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError, OSError):
        return str(timestamp)


def format_value(value: Any) -> str:
    """将普通字段或复杂控件值转换为可读文本。"""
    if value is None:
        return ""

    if isinstance(value, (dict, list)):
        return json.dumps(
            value,
            ensure_ascii=False,
            indent=2,
        )

    return str(value)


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


# ==================== 钉钉 OpenAPI ====================

class DingTalkApprovalAPI:
    """负责获取 accessToken 和查询审批实例详情。"""

    def __init__(
        self,
        client_id: str,
        client_secret: str,
    ) -> None:
        self.client_id = client_id
        self.client_secret = client_secret

        self._access_token: str | None = None
        self._access_token_expires_at = 0.0
        self._token_lock = asyncio.Lock()

    async def get_access_token(self) -> str:
        """获取并缓存企业内部应用 accessToken。"""
        now = time.monotonic()

        if (
            self._access_token
            and now < self._access_token_expires_at
        ):
            return self._access_token

        async with self._token_lock:
            now = time.monotonic()

            if (
                self._access_token
                and now < self._access_token_expires_at
            ):
                return self._access_token

            async with httpx.AsyncClient(timeout=30) as client:
                response = await client.post(
                    f"{DINGTALK_API_BASE}/v1.0/oauth2/accessToken",
                    json={
                        "appKey": self.client_id,
                        "appSecret": self.client_secret,
                    },
                )

            if response.status_code != 200:
                raise RuntimeError(
                    "获取 accessToken 失败："
                    f"HTTP {response.status_code}, "
                    f"{response.text[:1000]}"
                )

            data = response.json()
            token = data.get("accessToken")

            if not token:
                raise RuntimeError(
                    f"钉钉未返回 accessToken：{data}"
                )

            expire_in = int(data.get("expireIn", 7200))

            self._access_token = token
            self._access_token_expires_at = (
                time.monotonic()
                + max(expire_in - 300, 60)
            )

            return token

    async def get_instance_detail(
        self,
        process_instance_id: str,
    ) -> dict[str, Any]:
        """根据审批实例 ID 获取表单、任务和操作记录。"""
        access_token = await self.get_access_token()

        async with httpx.AsyncClient(timeout=30) as client:
            response = await client.get(
                f"{DINGTALK_API_BASE}"
                f"/v1.0/workflow/processInstances",
                params={
                    "processInstanceId": process_instance_id,
                },
                headers={
                    "x-acs-dingtalk-access-token": access_token,
                    "Content-Type": "application/json",
                },
            )

        if response.status_code != 200:
            raise RuntimeError(
                "查询审批实例详情失败："
                f"HTTP {response.status_code}, "
                f"{response.text[:1000]}"
            )

        data = response.json()
        result = data.get("result")

        if not isinstance(result, dict):
            raise RuntimeError(
                f"审批实例详情返回格式异常：{data}"
            )

        return result


# ==================== 审批事件处理 ====================

class ApprovalTaskEventHandler(
    dingtalk_stream.EventHandler
):
    """接收审批任务事件，筛选目标用户并输出状态变化。"""

    def __init__(
        self,
        api: DingTalkApprovalAPI,
        target_user_id: str,
        target_user_name: str,
    ) -> None:
        super().__init__()

        self.api = api
        self.target_user_id = target_user_id
        self.target_user_name = target_user_name

        # 当前已收到 start、但尚未收到结束事件的本地任务集合
        # 程序重启后该集合会清空
        self.active_tasks: dict[str, dict[str, Any]] = {}

        # 事件去重，防止钉钉重推导致重复输出
        self.seen_event_ids: set[str] = set()
        self.seen_event_order: deque[str] = deque()

    def is_duplicate_event(self, event_id: str) -> bool:
        if not event_id:
            return False

        if event_id in self.seen_event_ids:
            return True

        self.seen_event_ids.add(event_id)
        self.seen_event_order.append(event_id)

        # 限制内存中的去重记录数量
        if len(self.seen_event_order) > 2000:
            expired_id = self.seen_event_order.popleft()
            self.seen_event_ids.discard(expired_id)

        return False

    def get_task_key(
        self,
        data: dict[str, Any],
    ) -> str:
        """生成当前审批人任务的本地标识。"""
        task_id = data.get("taskId")

        if task_id not in (None, ""):
            return str(task_id)

        # 极少数事件没有 taskId 时的兜底标识
        return ":".join(
            [
                str(data.get("processInstanceId", "")),
                str(data.get("activityId", "")),
                self.target_user_id,
            ]
        )

    def print_instance_detail(
        self,
        detail: dict[str, Any],
        event_data: dict[str, Any],
    ) -> None:
        """输出审批实例、表单字段和目标任务详情。"""
        status = str(detail.get("status") or "")
        result = str(detail.get("result") or "")

        print("\n---------- 审批实例详情 ----------")
        print(
            "审批标题："
            f"{detail.get('title') or event_data.get('title') or '无'}"
        )
        print(
            "实例 ID："
            f"{event_data.get('processInstanceId') or '无'}"
        )
        print(
            "模板 Code："
            f"{event_data.get('processCode') or '无'}"
        )
        print(
            f"实例状态：{INSTANCE_STATUS_NAMES.get(status, status or '未知')}"
        )

        if result:
            print(
                f"审批结果：{RESULT_NAMES.get(result, result)}"
            )

        print(
            "发起人 userId："
            f"{detail.get('originatorUserId') or '无'}"
        )
        print(
            "发起人部门："
            f"{detail.get('originatorDeptName') or '无'}"
        )
        print(
            "实例创建时间："
            f"{detail.get('createTime') or '无'}"
        )
        print(
            "实例结束时间："
            f"{detail.get('finishTime') or '无'}"
        )

        form_values = detail.get(
            "formComponentValues"
        ) or []

        print("\n---------- 表单字段 ----------")

        if not form_values:
            print("未返回表单字段")
        else:
            for index, component in enumerate(
                form_values,
                start=1,
            ):
                name = component.get("name") or f"字段{index}"
                value = format_value(
                    component.get("value")
                )
                component_type = component.get(
                    "componentType"
                ) or "未知类型"

                print(f"{index}. {name}")
                print(f"   控件类型：{component_type}")
                print(f"   字段值：{value or '空'}")

                ext_value = component.get("extValue")

                if ext_value:
                    print(
                        "   扩展值："
                        f"{format_value(ext_value)}"
                    )

        tasks = detail.get("tasks") or []
        target_tasks = [
            task
            for task in tasks
            if str(task.get("userId") or "")
            == self.target_user_id
        ]

        print("\n---------- 当前用户的任务记录 ----------")

        if not target_tasks:
            print("实例详情中未找到该用户的任务记录")
        else:
            for task in target_tasks:
                task_status = str(
                    task.get("status") or ""
                )
                task_result = str(
                    task.get("result") or ""
                )

                print(
                    f"任务 ID：{task.get('taskId') or '无'}"
                )
                print(
                    "任务状态："
                    f"{TASK_STATUS_NAMES.get(task_status, task_status or '未知')}"
                )

                if task_result:
                    print(
                        "任务结果："
                        f"{RESULT_NAMES.get(task_result, task_result)}"
                    )

                print(
                    f"开始时间：{task.get('createTime') or '无'}"
                )
                print(
                    f"结束时间：{task.get('finishTime') or '无'}"
                )

                pc_url = task.get("pcUrl")

                if pc_url:
                    print(f"PC 详情地址：{pc_url}")

                print()

    async def process(
        self,
        event: dingtalk_stream.EventMessage,
    ) -> tuple[int, str]:
        """Stream SDK 收到事件后自动调用此方法。"""
        try:
            event_type = event.headers.event_type

            # 忽略其他类型的事件，并正常确认接收
            if event_type != "bpms_task_change":
                return AckMessage.STATUS_OK, "OK"

            event_id = event.headers.event_id or ""

            if self.is_duplicate_event(event_id):
                return AckMessage.STATUS_OK, "OK"

            data = event.data or {}

            staff_id = str(
                data.get("staffId")
                or data.get("staffid")
                or ""
            )

            # 只监控指定审批人的任务
            if staff_id != self.target_user_id:
                return AckMessage.STATUS_OK, "OK"

            change_type = str(data.get("type") or "")
            task_key = self.get_task_key(data)
            task_id = str(data.get("taskId") or "无")
            instance_id = str(
                data.get("processInstanceId") or ""
            )

            print("\n")
            print_line()

            if change_type == "start":
                is_new_task = (
                    task_key not in self.active_tasks
                )

                self.active_tasks[task_key] = dict(data)

                if is_new_task:
                    print(
                        f"🔔 {self.target_user_name} "
                        "收到新的待审批表单！"
                    )
                else:
                    print(
                        f"🔔 {self.target_user_name} "
                        "的待审批任务发生更新"
                    )

            elif change_type == "finish":
                self.active_tasks.pop(task_key, None)
                print(
                    f"📌 {self.target_user_name} "
                    "的一条审批任务已处理或转交"
                )

            elif change_type == "cancel":
                self.active_tasks.pop(task_key, None)
                print(
                    f"📌 {self.target_user_name} "
                    "的一条待审批任务已取消"
                )

            else:
                print(
                    f"📌 {self.target_user_name} "
                    f"的审批任务发生状态变化：{change_type or '未知'}"
                )

            print(f"事件类型：{change_type or '未知'}")
            print(f"审批人：{self.target_user_name}")
            print(f"审批人 userId：{staff_id}")
            print(f"任务 ID：{task_id}")
            print(f"实例 ID：{instance_id or '无'}")
            print(
                "任务创建时间："
                f"{format_timestamp(data.get('createTime'))}"
            )

            if data.get("finishTime"):
                print(
                    "任务结束时间："
                    f"{format_timestamp(data.get('finishTime'))}"
                )

            event_result = data.get("result")

            if event_result:
                print(
                    "事件结果："
                    f"{RESULT_NAMES.get(str(event_result), event_result)}"
                )

            if data.get("remark"):
                print(f"审批意见：{data['remark']}")

            print(
                "本地记录的待处理任务数："
                f"{len(self.active_tasks)}"
            )

            if PRINT_RAW_EVENT:
                print("\n---------- 原始事件 ----------")
                print(
                    json.dumps(
                        data,
                        ensure_ascii=False,
                        indent=2,
                        default=str,
                    )
                )

            # 新任务和状态变化都尝试查询一次最新详情
            if instance_id:
                try:
                    detail = (
                        await self.api.get_instance_detail(
                            instance_id
                        )
                    )
                    self.print_instance_detail(
                        detail,
                        data,
                    )
                except Exception as detail_error:
                    print("\n---------- 详情获取失败 ----------")
                    print(str(detail_error))
                    print(
                        "事件本身已成功接收。"
                        "请检查 Workflow.Instance.Read 权限。"
                    )

            print_line()
            print("继续等待新的审批事件……", flush=True)

            return AckMessage.STATUS_OK, "OK"

        except Exception as error:
            # 事件已经收到，程序内部错误只记录，不自动操作审批
            print(
                f"\n处理审批事件时发生异常：{error}",
                flush=True,
            )

            try:
                print(
                    json.dumps(
                        event.data,
                        ensure_ascii=False,
                        indent=2,
                        default=str,
                    )
                )
            except Exception:
                pass

            # 返回成功，避免同一事件因本地显示错误而不断重推
            return AckMessage.STATUS_OK, "OK"


# ==================== 主程序 ====================

def main() -> None:
    if DINGTALK_CLIENT_SECRET.startswith("请替换"):
        raise ValueError(
            "请先填写 DINGTALK_CLIENT_SECRET"
        )

    if not TARGET_USER_ID.strip():
        raise ValueError(
            "请先填写被监控审批人的 TARGET_USER_ID"
        )

    logging.basicConfig(
        level=logging.INFO,
        format=(
            "%(asctime)s %(levelname)s "
            "%(name)s: %(message)s"
        ),
    )

    print_line()
    print("钉钉指定用户待审批任务监控程序")
    print_line()
    print(f"监控人员：{TARGET_USER_NAME}")
    print(f"监控 userId：{TARGET_USER_ID}")
    print("接收事件：bpms_task_change")
    print("程序不会同意、拒绝或修改任何审批")
    print("启动后产生的新事件才会推送，请保持程序运行")
    print("按 Ctrl+C 停止程序")
    print_line()

    api = DingTalkApprovalAPI(
        DINGTALK_CLIENT_ID,
        DINGTALK_CLIENT_SECRET,
    )

    handler = ApprovalTaskEventHandler(
        api=api,
        target_user_id=TARGET_USER_ID,
        target_user_name=TARGET_USER_NAME,
    )

    credential = dingtalk_stream.Credential(
        DINGTALK_CLIENT_ID,
        DINGTALK_CLIENT_SECRET,
    )

    stream_client = (
        dingtalk_stream.DingTalkStreamClient(
            credential
        )
    )

    # 注册所有事件的统一处理器，处理器内部再筛选审批事件
    stream_client.register_all_event_handler(
        handler
    )

    # 建立长连接并持续运行，网络断开后 SDK 会尝试重连
    stream_client.start_forever()


if __name__ == "__main__":
    main()
