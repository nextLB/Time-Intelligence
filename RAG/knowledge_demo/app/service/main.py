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


@asynccontextmanager
async def lifespan(app: FastAPI):
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    t = time.perf_counter()
    from manager import boot
    boot(state)
    eng=state["engine"]
    log.info("engine ready in %.1fs | %s", time.perf_counter() - t, eng.health())
    try:
        yield
    finally:
        state.clear()


app = FastAPI(title="RAG Demo RAG Service", version="1.0", lifespan=lifespan)


@app.middleware("http")
async def request_id_mw(request: Request, call_next):
    rid = request.headers.get("X-Request-ID") or uuid.uuid4().hex[:12]
    request.state.rid = rid
    response = await call_next(request)
    response.headers["X-Request-ID"] = rid
    return response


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


@app.get("/health/live")
def health_live():
    return {"status": "ok"}


@app.get("/health/ready")
def health_ready(request: Request):
    eng = state.get("engine")
    if eng is None or not eng.ready:
        return JSONResponse(status_code=503, content={"ready": False, "reason": "starting"})
    if not eng.ping():
        return JSONResponse(status_code=503, content={"ready": False, "reason": "milvus_unreachable"})
    return {"ready": True, **eng.health()}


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


@app.post("/v1/business/search")
def business_search(req: SearchRequest, request: Request):
    _check_token(request)
    _engine(request)
    result=state["business"].search(req.query,req.top_k,req.filters,req.use_cache)
    result["request_id"]=request.state.rid
    return result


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
