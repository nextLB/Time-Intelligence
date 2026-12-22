"""只读查询钉钉审批。按模板和时间段分页，返回前只保留本人的运行中任务。"""

import asyncio
import time
from collections import Counter

import httpx


# 每次查询新建一个实例，模板、节点明细、错误计数和截止时间均属于本次查询。
# 调用方通过 run 获取结果，不能跨账号复用该实例。
class ApprovalProvider:
    """一次查询共用一个连接池，模板和实例查询共用并发上限。"""

    def __init__(self, uid, codes, days, timeout, concurrency=4, auto_expand=True):
        if not uid or not 1 <= days <= 120:
            raise ValueError("缺少绑定身份或时间范围不正确")
        self.uid = uid
        self.codes = list(dict.fromkeys(codes))
        self.days = days
        self.auto_expand = auto_expand
        self.scanned_days = 0
        self.timeout = max(1, timeout)
        self.parallel = max(1, min(8, concurrency))
        self.items = {}
        self.errors = Counter()
        self.expected = None
        self.templates = {}
        self.visited = set()
        self.instances = set()
        self.completed = 0

    # 对网络传输异常和指定的暂时性 HTTP 错误最多尝试三次，其他 HTTP 错误直接上报。
    async def request(self, method, path, **kwargs):
        """仅用于读取接口。瞬时网络错误、限流和服务端异常最多重试两次。"""
        for attempt in range(3):
            try:
                response = await self.client.request(method, path, **kwargs)
                response.raise_for_status()
                data = response.json()
                if not isinstance(data, dict) or data.get("result") is None:
                    raise ValueError("响应缺少结果")
                return data["result"]
            except httpx.HTTPStatusError as exc:
                if (
                    exc.response.status_code not in (408, 429, 500, 502, 503, 504)
                    or attempt == 2
                ):
                    raise
            except httpx.TransportError:
                if attempt == 2:
                    raise
            await asyncio.sleep(0.5 * 2**attempt)

    # 指定模板或天数时只查局部范围，不能用本人全部待审批数判断局部明细是否齐全。
    async def discover(self):
        if self.codes:
            self.templates = dict.fromkeys(self.codes, "")
            return
        if self.auto_expand:
            await self.check_total()
        await self.catalog()

    async def check_total(self):
        try:
            count = await self.request(
                "GET",
                "/v1.0/workflow/processes/todoTasks/numbers",
                params={"userId": self.uid},
            )
            if type(count) is not int or count < 0:
                raise ValueError("数量格式异常")
            self.expected = count
        except Exception:
            self.errors["本人待审批总数未能核对"] += 1

    async def catalog(self):
        # 模板的发起权限和审批权限不同。这里只取应用可见的模板编号，不返回企业模板清单。
        token = 0
        seen = set()
        try:
            while True:
                if token in seen or len(seen) >= 1000:
                    raise ValueError("模板分页异常")
                seen.add(token)
                page = await self.request(
                    "GET",
                    "/v1.0/workflow/processes/userVisibilities/templates",
                    params={"maxResults": 100, "nextToken": token},
                )
                if not isinstance(page.get("processList"), list):
                    raise ValueError("模板列表异常")
                for template in page["processList"]:
                    code = str(template.get("processCode") or "").strip()
                    if code:
                        self.templates[code] = template.get("name") or ""
                    else:
                        self.errors["模板缺少编号"] += 1
                token = int(page.get("nextToken") or 0)
                if not token:
                    break
        except Exception:
            self.errors["模板列表读取不完整"] += 1

    async def detail(self, code, iid):
        detail = await self.request(
            "GET", "/v1.0/workflow/processInstances", params={"processInstanceId": iid}
        )
        # 审批实例仍在运行不代表轮到本人处理，还要逐个核对节点的执行人和状态。
        if detail.get("status") not in (None, "RUNNING"):
            return
        if not isinstance(detail.get("tasks"), list):
            raise ValueError("审批任务列表异常")
        for task in detail["tasks"]:
            if (
                str(task.get("userId") or "").strip() != self.uid
                or task.get("status") != "RUNNING"
            ):
                continue
            tid = str(task.get("taskId") or "")
            if not tid:
                self.errors["任务缺少编号"] += 1
                continue
            from dingtalk_tools import _compact_form_values

            # 同一审批实例可以包含多个任务节点。用实例号和任务号共同去重，保留不同节点。
            self.items[(iid, tid)] = {
                "source": "approval",
                "category": "待审批",
                "processCode": code,
                "templateName": self.templates[code],
                "processInstanceId": iid,
                "taskId": task["taskId"],
                "actionerUserId": self.uid,
                "title": detail.get("title") or "",
                "originatorUserId": detail.get("originatorUserId") or "",
                "originatorDeptName": detail.get("originatorDeptName") or "",
                "taskCreateTime": task.get("createTime"),
                "formComponentValues": _compact_form_values(
                    detail.get("formComponentValues") or []
                ),
            }

    # 按模板和时间段分页读取实例，再查详情确定当前处理人。分页标记重复时停止，避免死循环。
    async def scan(self, code, start, end):
        self.visited.add(code)
        seen = set()
        token = 0
        while True:
            if token in seen or len(seen) >= 1000:
                raise ValueError("实例分页异常")
            seen.add(token)
            page = await self.request(
                "POST",
                "/v1.0/workflow/processes/instanceIds/query",
                json={
                    "processCode": code,
                    "startTime": start,
                    "endTime": end,
                    "nextToken": token,
                    "maxResults": 20,
                    "statuses": ["RUNNING"],
                },
            )
            if not isinstance(page.get("list"), list):
                raise ValueError("实例列表异常")
            for raw in page["list"]:
                iid = str(raw or "")
                if not iid:
                    self.errors["实例缺少编号"] += 1
                    continue
                if iid in self.instances:
                    continue
                self.instances.add(iid)
                try:
                    await self.detail(code, iid)
                except Exception:
                    self.errors["实例详情读取失败"] += 1
            token = int(page.get("nextToken") or 0)
            if not token:
                break
        self.completed += 1

    async def collect(self):
        await self.discover()
        end = int(time.time() * 1000)
        # 配置值控制首次回溯。本人总数无法核对时继续补查，明确指定的范围绝不扩大。
        remaining = 120 if self.auto_expand and not self.codes else self.days
        while remaining > 0:
            span = min(remaining, self.days if not self.scanned_days else 90)
            start = end - span * 86400000
            queue = iter(self.templates)

            async def worker():
                for code in queue:
                    try:
                        await self.scan(code, start, end)
                    except Exception:
                        self.errors["模板时间段查询失败"] += 1

            async with asyncio.TaskGroup() as group:
                for _ in range(self.parallel):
                    group.create_task(worker())
            self.scanned_days += span
            remaining -= span
            end = start
            # 全范围查询与本人总数相符后，无需继续扫描更早的实例。
            if (
                self.expected is not None
                and len(self.items) == self.expected
                and not self.errors
            ):
                break

    # 返回已核实的任务和覆盖信息。超时或总数不一致时，已查明细仍可展示，但必须提示未查全。
    async def run(self):
        from ding_talk_class import ding_talk_mcp_tools as api

        try:
            async with asyncio.timeout(self.timeout):
                token = await api.get_access_token()
                async with httpx.AsyncClient(
                    base_url=api.DINGTALK_API_BASE,
                    headers={"x-acs-dingtalk-access-token": token},
                    timeout=15,
                ) as self.client:
                    await self.collect()
        except TimeoutError:
            self.errors["查询达到时间上限"] += 1
        except Exception:
            self.errors["钉钉接口连接失败"] += 1
        if self.expected is not None and len(self.items) != self.expected:
            self.errors["明细与本人待审批总数不一致"] += 1
        if not self.templates and self.expected != 0:
            self.errors["没有可查询模板"] += 1
        ok = bool(self.items or self.completed or self.expected is not None)
        return sorted(
            self.items.values(),
            key=lambda x: (
                str(x["taskCreateTime"] or ""),
                x["processInstanceId"],
                str(x["taskId"]),
            ),
        ), {
            "success": ok,
            "complete": not self.errors,
            "errors": dict(self.errors),
            "templateCount": len(self.templates),
            "visitedTemplates": len(self.visited),
            "days": self.scanned_days,
            "expected": self.expected,
            "found": len(self.items),
            "scope": "指定模板" if self.codes else "应用可见模板",
        }
