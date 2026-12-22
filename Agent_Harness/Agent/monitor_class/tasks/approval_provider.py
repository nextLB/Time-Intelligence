"""只读查询钉钉审批。按模板和时间段分页，返回前只保留本人的运行中任务。"""

import asyncio
import logging
import random
import time
from collections import Counter

import httpx

from config import (
    DINGTALK_QPS_CONCURRENCY,
    DINGTALK_QPS_MIN_INTERVAL_SECONDS,
    DINGTALK_QPS_RETRY_BASE_SECONDS,
    DINGTALK_QPS_RETRY_MAX,
)


logger = logging.getLogger("agent_engine")

RETRYABLE_HTTP_STATUS = {408, 429, 500, 502, 503, 504}
QPS_LIMIT_CODE = "Forbidden.AccessDenied.QpsLimitForAppkeyAndApi"


def _is_qps_limited(exc: httpx.HTTPStatusError) -> bool:
    """识别钉钉 QPS 流控：HTTP 403 + 特定业务错误码。"""
    response = exc.response

    if response is None or response.status_code != 403:
        return False

    try:
        payload = response.json()
    except Exception:
        payload = None

    if isinstance(payload, dict):
        code = str(payload.get("code") or "")
        if code == QPS_LIMIT_CODE or "QpsLimit" in code:
            return True
        message = str(payload.get("message") or "")
        return "qps" in message.lower() or QPS_LIMIT_CODE in message

    try:
        text = response.text or ""
    except Exception:
        text = ""
    return QPS_LIMIT_CODE in text or "QpsLimit" in text


def _describe_failure(exc: Exception) -> str:
    """把请求异常归类成可放入错误计数的短标签。"""
    if isinstance(exc, httpx.HTTPStatusError):
        if _is_qps_limited(exc):
            return "QPS限流"
        return f"HTTP {exc.response.status_code}"
    if isinstance(exc, httpx.TransportError):
        return "网络异常"
    if isinstance(exc, ValueError):
        return "响应异常"
    return type(exc).__name__


# 每次查询新建一个实例，模板、节点明细、错误计数和截止时间均属于本次查询。
# 调用方通过 run 获取结果，不能跨账号复用该实例。
class ApprovalProvider:
    """一次查询共用一个连接池，模板和实例查询共用并发上限。"""

    def __init__(
        self,
        uid,
        codes,
        days,
        timeout,
        concurrency=None,
        auto_expand=True,
        min_interval=None,
        max_attempts=None,
        retry_base_seconds=None,
    ):
        if not uid or not 1 <= days <= 120:
            raise ValueError("缺少绑定身份或时间范围不正确")
        self.uid = uid
        self.codes = list(dict.fromkeys(codes))
        self.days = days
        self.auto_expand = auto_expand
        self.scanned_days = 0
        self.timeout = max(1, timeout)
        parallel = (
            DINGTALK_QPS_CONCURRENCY
            if concurrency is None
            else concurrency
        )
        self.parallel = max(1, min(8, int(parallel)))
        self.min_interval = max(
            0.0,
            float(
                DINGTALK_QPS_MIN_INTERVAL_SECONDS
                if min_interval is None
                else min_interval
            ),
        )
        self.max_attempts = max(
            1,
            int(DINGTALK_QPS_RETRY_MAX if max_attempts is None else max_attempts),
        )
        self.retry_base_seconds = max(
            0.1,
            float(
                DINGTALK_QPS_RETRY_BASE_SECONDS
                if retry_base_seconds is None
                else retry_base_seconds
            ),
        )
        self._pace_lock = asyncio.Lock()
        self._next_request_at = 0.0
        self.qps_failures = 0
        self.used_todo_count = False
        self.items = {}
        self.errors = Counter()
        self.expected = None
        self.templates = {}
        self.visited = set()
        self.instances = set()
        self.completed = 0

    async def _wait_rate_limit(self):
        """按最小间隔控制请求起点，避免并发模板扫描瞬时打满 QPS。"""
        if self.min_interval <= 0:
            return

        async with self._pace_lock:
            now = time.monotonic()
            wait = self._next_request_at - now
            if wait > 0:
                await asyncio.sleep(wait)
            self._next_request_at = time.monotonic() + self.min_interval

    def _retry_delay(self, attempt):
        delay = min(30.0, self.retry_base_seconds * (2**attempt))
        return delay + random.uniform(0, self.retry_base_seconds * 0.5)

    # 对网络传输异常、暂时性 HTTP 错误和钉钉 QPS 403 做指数退避重试；
    # 其他 403/4xx 直接上报，不盲目重试。
    async def request(self, method, path, **kwargs):
        """仅用于读取接口。瞬时网络错误、限流和服务端异常做有限次重试。"""
        for attempt in range(self.max_attempts):
            await self._wait_rate_limit()
            try:
                response = await self.client.request(method, path, **kwargs)
                response.raise_for_status()
                data = response.json()
                if not isinstance(data, dict) or data.get("result") is None:
                    raise ValueError("响应缺少结果")
                return data["result"]
            except httpx.HTTPStatusError as exc:
                qps_limited = _is_qps_limited(exc)
                status_code = exc.response.status_code
                retryable = (
                    status_code in RETRYABLE_HTTP_STATUS or qps_limited
                )
                if not retryable or attempt >= self.max_attempts - 1:
                    raise
                if qps_limited:
                    self.qps_failures += 1
                delay = self._retry_delay(attempt)
                logger.warning(
                    "钉钉审批接口请求受限，将重试 "
                    f"path={path} status={status_code} "
                    f"qps_limited={qps_limited} "
                    f"attempt={attempt + 1}/{self.max_attempts} "
                    f"sleep={delay:.2f}s"
                )
            except httpx.TransportError as exc:
                if attempt >= self.max_attempts - 1:
                    raise
                delay = self._retry_delay(attempt)
                logger.warning(
                    "钉钉审批接口网络异常，将重试 "
                    f"path={path} attempt={attempt + 1}/{self.max_attempts} "
                    f"sleep={delay:.2f}s error={exc}"
                )
            await asyncio.sleep(delay)

        raise RuntimeError("请求重试次数已用尽")

    # 指定模板或天数时只查局部范围，不能用本人全部待审批数判断局部明细是否齐全。
    async def discover(self):
        if self.codes:
            self.templates = dict.fromkeys(self.codes, "")
            return
        if self.auto_expand:
            await self.check_total()
            # 本人待审批总数为 0 时无需再遍历模板，直接得到完整空结果。
            if self.expected == 0:
                self.used_todo_count = True
                logger.info(
                    f"钉钉待审批总数为 0，跳过模板遍历 user_id={self.uid}"
                )
                return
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
        except Exception as exc:
            self.errors["本人待审批总数未能核对"] += 1
            logger.warning(
                f"钉钉待审批总数核对失败 user_id={self.uid} "
                f"reason={_describe_failure(exc)} error={exc}"
            )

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
        except Exception as exc:
            self.errors["模板列表读取不完整"] += 1
            logger.warning(
                "钉钉审批模板列表读取失败 "
                f"user_id={self.uid} reason={_describe_failure(exc)} error={exc}"
            )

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
                except Exception as exc:
                    self.errors[f"实例详情读取失败（{_describe_failure(exc)}）"] += 1
                    logger.warning(
                        "钉钉审批实例详情读取失败 "
                        f"instance_id={iid} code={code} "
                        f"reason={_describe_failure(exc)} error={exc}"
                    )
            token = int(page.get("nextToken") or 0)
            if not token:
                break
        self.completed += 1

    async def collect(self):
        await self.discover()
        # 总数为 0 时已由 discover 判定没有待审批，不再遍历模板。
        if self.expected == 0:
            return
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
                    except Exception as exc:
                        reason = _describe_failure(exc)
                        self.errors[f"模板时间段查询失败（{reason}）"] += 1
                        logger.warning(
                            "钉钉审批模板时间段查询失败 "
                            f"code={code} start={start} end={end} "
                            f"reason={reason} error={exc}"
                        )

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
            # 触发过 QPS 限流时不再扩大时间范围，避免请求量翻倍继续撞限流。
            if self.qps_failures:
                logger.warning(
                    "钉钉审批查询触发过 QPS 限流，停止扩大时间范围 "
                    f"user_id={self.uid} scanned_days={self.scanned_days} "
                    f"qps_failures={self.qps_failures}"
                )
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
            logger.warning(
                f"钉钉审批查询达到时间上限 user_id={self.uid} "
                f"timeout={self.timeout}s"
            )
        except Exception as exc:
            self.errors["钉钉接口连接失败"] += 1
            logger.exception(
                f"钉钉审批查询接口连接失败 user_id={self.uid} error={exc}"
            )
        if self.expected is not None and len(self.items) != self.expected:
            self.errors["明细与本人待审批总数不一致"] += 1
        if not self.templates and self.expected != 0 and not self.used_todo_count:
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
            "days": (
                self.days
                if self.used_todo_count and self.scanned_days == 0
                else self.scanned_days
            ),
            "usedTodoCount": bool(self.used_todo_count),
            "expected": self.expected,
            "found": len(self.items),
            "scope": "指定模板" if self.codes else "应用可见模板",
        }
