from __future__ import annotations

import hmac
import logging
import os
import time
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from ingest.config import load_config
from .engine import BadRequest, Busy, Engine, NotFound

log = logging.getLogger("ds3.rag")
state: dict = {}


# 先恢复知识库再启动目录同步，退出时等待工作线程停止后释放共享状态。
@asynccontextmanager
async def lifespan(app: FastAPI):
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    t = time.perf_counter()
    from manager import boot
    boot(state)
    import folder_sync
    sync_thread=folder_sync.start(state)
    eng=state["engine"]
    log.info("engine ready in %.1fs | %s", time.perf_counter() - t, eng.health())
    try:
        yield
    finally:
        folder_sync.stop.set()
        sync_thread.join()
        state.clear()


app = FastAPI(title="RAG Demo RAG Service", version="1.0", lifespan=lifespan)


# 为请求保留或生成追踪编号，便于从接口错误定位对应日志。
@app.middleware("http")
async def request_id_mw(request: Request, call_next):
    rid = request.headers.get("X-Request-ID") or uuid.uuid4().hex[:12]
    request.state.rid = rid
    response = await call_next(request)
    response.headers["X-Request-ID"] = rid
    return response


# 配置了服务令牌时才验证请求。此令牌不同于大模型供应商的密钥。
def _check_token(request: Request) -> None:
    token = os.environ.get("RAG_SERVICE_TOKEN")
    if not token:
        return
    got = request.headers.get("Authorization", "")
    expect = f"Bearer {token}"
    if not hmac.compare_digest(got, expect):
        raise BadRequest("unauthorized", "令牌无效")


def _err(status: int, code: str, message: str, request: Request) -> JSONResponse:
    rid = getattr(request.state, "rid", "")
    return JSONResponse(status_code=status,
                        content={"error": {"code": code, "message": message}, "request_id": rid})


@app.exception_handler(BadRequest)
async def bad_handler(request: Request, exc: BadRequest):
    status = 401 if exc.code == "unauthorized" else 400
    return _err(status, exc.code, exc.message, request)


@app.exception_handler(NotFound)
async def nf_handler(request: Request, exc: NotFound):
    return _err(404, exc.code, exc.message, request)


@app.exception_handler(Busy)
async def busy_handler(request: Request, exc: Busy):
    return _err(429, exc.code, exc.message, request)


class SearchFilters(BaseModel):
    model_config = ConfigDict(extra="forbid")
    category_prefix: str | None = None
    kind: str | None = None
    doc_id: str | None = None


class SearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: str = Field(min_length=1, max_length=2048)
    top_k: int = Field(default=4, ge=1, le=10)
    use_cache: bool = True
    filters: SearchFilters | None = None


class FetchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    doc_id: str | None = None
    section: str | None = None
    page: int | None = None
    chunk_ids: list[str] | None = None
    expand: str = "none"


def _engine(request: Request) -> Engine:
    eng = state.get("engine")
    if eng is None or not eng.ready:
        raise Busy("服务尚未就绪")
    return eng


# 仅确认服务进程可响应，不代表索引已经加载。
@app.get("/health/live")
def health_live():
    return {"status": "ok"}


# 返回当前集合和数据规模，便于确认检索服务已可用。
@app.get("/health/ready")
def health_ready(request: Request):
    eng = state.get("engine")
    if eng is None or not eng.ready:
        return JSONResponse(status_code=503, content={"ready": False, "reason": "starting"})
    if not eng.ping():
        return JSONResponse(status_code=503, content={"ready": False, "reason": "milvus_unreachable"})
    return {"ready": True, **eng.health()}


# 通用混合检索，适合检查原始排序和过滤条件。
@app.post("/v1/search")
def search(req: SearchRequest, request: Request):
    _check_token(request)
    eng = _engine(request)
    try:
        result = eng.search(req.query, req.top_k, req.filters, req.use_cache)
    except BadRequest:
        raise
    except Busy:
        raise
    result["request_id"] = request.state.rid
    return result


# 业务检索在普通召回之上处理型号、意图、追问和无依据场景。
@app.post("/v1/business/search")
def business_search(req: SearchRequest, request: Request):
    _check_token(request)
    _engine(request)
    result=state["business"].search(req.query,req.top_k,req.filters,req.use_cache)
    result["request_id"]=request.state.rid
    return result


# 按分块、章节或页码回取原文，为候选证据补全上下文。
@app.post("/v1/fetch")
def fetch(req: FetchRequest, request: Request):
    _check_token(request)
    eng = _engine(request)
    payload = req.model_dump(exclude_none=True)
    result = eng.fetch(payload)
    result["request_id"] = request.state.rid
    return result


@app.get("/v1/docs")
def docs(request: Request, category_prefix: str | None = None, kind: str | None = None):
    _check_token(request)
    eng = _engine(request)
    result = eng.docs(category_prefix=category_prefix, kind=kind)
    result["request_id"] = request.state.rid
    return result


def main() -> None:
    import uvicorn

    cfg = load_config()
    svc = cfg.get("service", {})
    uvicorn.run(app, host=svc.get("host", "127.0.0.1"), port=int(svc.get("port", 18090)),
                log_level="info")


if __name__ == "__main__":
    main()
