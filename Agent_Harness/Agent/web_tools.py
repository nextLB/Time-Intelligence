
"""联网工具：全网搜索与网页正文抓取（带本地磁盘缓存）。"""

from __future__ import annotations

import hashlib
import html as html_lib
import json
import logging
import re
import threading
import time
from pathlib import Path

import requests
from langchain_core.tools import tool

from config import (
    BOCHA_API_KEY,
    BOCHA_API_URL,
    WEB_CACHE_DIR,
    WEB_CACHE_TTL_SECONDS,
    WEB_FETCH_MAX_CHARS,
    WEB_FETCH_TIMEOUT,
    WEB_SEARCH_COUNT,
    WEB_SEARCH_MAX_CHARS,
    WEB_SEARCH_SUMMARY_CHARS,
    WEB_SEARCH_TIMEOUT,
)
from tool_runtime import emit_tool_progress


logger = logging.getLogger("agent_engine")

_cache_lock = threading.Lock()


# ------------------------------------------------------------
# 内部：截断 / 缓存 / 解码 / 正文抽取
# ------------------------------------------------------------

def _truncate(text: str, max_chars: int) -> str:
    """超长文本截断，并明确告知模型内容不完整。"""
    if len(text) <= max_chars:
        return text

    return text[:max_chars] + "\n...[内容已截断]"


def _cache_file(key: str) -> Path:
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:32]
    return WEB_CACHE_DIR / f"{digest}.json"


def _cache_get(key: str) -> str | None:
    """读取未过期的缓存；不存在或已过期返回 None。"""
    path = _cache_file(key)

    if not path.exists():
        return None

    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None

    try:
        age = time.time() - float(data.get("ts", 0))
    except (TypeError, ValueError):
        return None

    if age > WEB_CACHE_TTL_SECONDS:
        return None

    value = data.get("value")
    return value if isinstance(value, str) else None


def _cache_set(key: str, value: str) -> None:
    """写缓存；失败只告警，不影响主流程。"""
    try:
        WEB_CACHE_DIR.mkdir(parents=True, exist_ok=True)

        with _cache_lock:
            _cache_file(key).write_text(
                json.dumps(
                    {"ts": time.time(), "value": value},
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
    except Exception:
        logger.warning("写入联网缓存失败", exc_info=True)


def _decode(resp) -> str:
    """响应头 charset → meta charset → 嗅探。

    requests 在响应头未声明 charset 时默认 ISO-8859-1，
    直接用 apparent_encoding 覆盖会把中文判成 MacRoman 之类。
    """
    enc = (resp.encoding or "").lower()

    if not enc or enc == "iso-8859-1":
        meta = re.search(
            rb'charset=["\']?([\w-]+)',
            resp.content[:4096],
            re.I,
        )

        if meta:
            enc = meta.group(1).decode("ascii", "ignore").lower()
        else:
            enc = (resp.apparent_encoding or "utf-8").lower()

    try:
        return resp.content.decode(enc, errors="ignore")
    except LookupError:
        return resp.content.decode("utf-8", errors="ignore")


def _extract_text(raw: bytes | str) -> str:
    """优先 trafilatura（可直接吃 bytes），否则退回正则。"""
    try:
        import trafilatura

        text = trafilatura.extract(raw) or ""

        if text.strip():
            return text.strip()
    except ImportError:
        logger.warning("未安装 trafilatura，退回正则提取正文")

    html = (
        raw.decode("utf-8", errors="ignore")
        if isinstance(raw, bytes)
        else raw
    )

    # 先解实体，否则 &lt;style&gt; 这类转义标签剥不掉
    html = html_lib.unescape(html)
    html = re.sub(
        r"(?is)<(script|style)[^>]*>.*?</\1>",
        " ",
        html,
    )
    html = re.sub(r"(?s)<[^>]+>", " ", html)
    html = re.sub(r"\s+", " ", html)

    return html.strip()


# ------------------------------------------------------------
# 工具 1：全网搜索
# ------------------------------------------------------------

@tool
def web_search(query: str, freshness: str = "noLimit") -> str:
    """联网搜索实时信息：新闻、价格、版本号、时事、政策等知识库里没有的内容。

    调用前请先把用户话语中的相对时间（今天、昨天、最近）换算成具体日期，
    需要时先调用 get_current_datetime 获取当前日期。
    query 必须是完整的搜索词，不要带"帮我查一下""最新消息"这类口语前后缀。
    freshness 可选：noLimit / oneDay / oneWeek / oneMonth / oneYear。
    """
    if not BOCHA_API_KEY:
        return (
            "联网搜索不可用：未配置 BOCHA_API_KEY。"
            "请基于已有知识回答，并说明无法联网核实。"
        )

    query = (query or "").strip()

    if not query:
        return "联网搜索失败：query 为空。"

    cache_key = f"search|{query}|{freshness}"
    cached = _cache_get(cache_key)

    if cached:
        logger.info(f"联网搜索命中缓存 query={query!r}")
        emit_tool_progress("命中本地搜索缓存")
        return cached

    emit_tool_progress("正在请求联网搜索…")

    try:
        resp = requests.post(
            BOCHA_API_URL,
            headers={
                "Authorization": f"Bearer {BOCHA_API_KEY}",
                "Content-Type": "application/json",
            },
            json={
                "query": query,
                "freshness": freshness,
                "summary": True,
                "count": WEB_SEARCH_COUNT,
            },
            timeout=WEB_SEARCH_TIMEOUT,
        )
        resp.raise_for_status()
        payload = resp.json()
    except Exception as exc:
        # 降级：返回可读文本，让模型自然地说明"没能联网"
        logger.exception(f"联网搜索失败 query={query!r}")
        emit_tool_progress(f"联网搜索失败：{exc}")
        return (
            f"联网搜索失败：{exc}。"
            "请基于已有知识回答，并说明未能联网核实。"
        )

    emit_tool_progress("正在整理搜索结果…")

    pages = (
        (payload.get("data") or {})
        .get("webPages", {})
        .get("value")
        or []
    )

    if not pages:
        emit_tool_progress("未检索到相关结果")
        return f"未检索到与「{query}」相关的结果。"

    parts: list[str] = []

    for index, page in enumerate(pages, start=1):
        summary = (
            page.get("summary") or page.get("snippet") or ""
        ).strip()[:WEB_SEARCH_SUMMARY_CHARS]

        parts.append(
            f"[{index}] {page.get('name') or '无标题'}\n"
            f"URL: {page.get('url') or ''}\n"
            f"来源: {page.get('siteName') or ''} "
            f"发布时间: {page.get('datePublished') or '未知'}\n"
            f"摘要: {summary}"
        )

    result = _truncate("\n\n".join(parts), WEB_SEARCH_MAX_CHARS)
    _cache_set(cache_key, result)

    logger.info(f"联网搜索完成 query={query!r} 命中={len(pages)}")
    emit_tool_progress(f"搜索完成，共 {len(pages)} 条结果")

    return result


# ------------------------------------------------------------
# 工具 2：抓取网页正文
# ------------------------------------------------------------

@tool
def fetch_page(url: str) -> str:
    """抓取指定网页的正文，用于搜索摘要不够详细时深挖原文。

    只能抓取公开可访问的静态网页；需要登录或有反爬的站点会失败。
    """
    url = (url or "").strip()

    if not url.startswith(("http://", "https://")):
        return "抓取失败：url 必须以 http:// 或 https:// 开头。"

    cache_key = f"fetch|{url}"
    cached = _cache_get(cache_key)

    if cached:
        logger.info(f"网页抓取命中缓存 url={url!r}")
        emit_tool_progress("命中网页抓取缓存")
        return cached

    emit_tool_progress("正在抓取网页…")

    try:
        resp = requests.get(
            url,
            headers={
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/120.0 Safari/537.36"
                )
            },
            timeout=WEB_FETCH_TIMEOUT,
        )
        resp.raise_for_status()
    except Exception as exc:
        logger.exception(f"网页抓取失败 url={url!r}")
        emit_tool_progress(f"网页抓取失败：{exc}")
        return f"网页抓取失败：{exc}"

    emit_tool_progress("正在提取网页正文…")

    text = _extract_text(resp.content)

    if not text:
        emit_tool_progress("未提取到正文")
        return "抓取成功，但未能提取出正文内容。"

    result = _truncate(f"来源: {url}\n\n{text}", WEB_FETCH_MAX_CHARS)
    _cache_set(cache_key, result)

    emit_tool_progress(f"抓取完成，正文 {len(text)} 字符")

    return result



