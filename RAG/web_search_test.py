"""博查联网工具独立测试脚本（修正版，Key 硬编码）。

用法：
    python web_search_test.py
    python web_search_test.py "英伟达最新财报" "https://news.qq.com"

注意：换 URL 测试前先删掉 _web_cache_test/ 目录，否则会命中旧缓存。

验证通过后，把 web_search / fetch_page 搬到 web_tools.py，
加上 @tool 装饰器、常量改为从 config 读取即可。
"""

from __future__ import annotations

import hashlib
import html as html_lib
import json
import re
import sys
import time
from pathlib import Path

import requests


# ============================================================
# 配置（测试用硬编码，移植时改成从 config 读取）
# ============================================================

# ↓↓↓ 把下面这行换成你的真实 Key ↓↓↓
BOCHA_API_KEY = ""

BOCHA_API_URL = "https://api.bocha.cn/v1/web-search"

WEB_SEARCH_COUNT = 8
WEB_SEARCH_TIMEOUT = 15
WEB_SEARCH_MAX_CHARS = 8000

# 单条摘要上限：实测 8 条共约 7700 字符，控一下 token
WEB_SEARCH_SUMMARY_CHARS = 1000

WEB_FETCH_TIMEOUT = 20
WEB_FETCH_MAX_CHARS = 6000

WEB_CACHE_TTL_SECONDS = 21600
WEB_CACHE_DIR = Path(__file__).resolve().parent / "_web_cache_test"


# ============================================================
# 工具函数（与最终 web_tools.py 保持一致）
# ============================================================

def _truncate(text: str, max_chars: int) -> str:
    if len(text) <= max_chars:
        return text
    return text[:max_chars] + "\n...[内容已截断]"


def _cache_file(key: str) -> Path:
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:32]
    return WEB_CACHE_DIR / f"{digest}.json"


def _cache_get(key: str) -> str | None:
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
    try:
        WEB_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        _cache_file(key).write_text(
            json.dumps(
                {"ts": time.time(), "value": value},
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
    except Exception as exc:
        print(f"  [warn] 写入缓存失败：{exc}")


def _decode(resp) -> str:
    """按 响应头 charset → meta charset → 嗅探 的顺序解码。

    requests 在响应头未声明 charset 时会默认 ISO-8859-1，
    此时直接用 apparent_encoding 覆盖，中文页面容易出乱码。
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
    """提取正文：优先 trafilatura（可直接吃 bytes），否则退回正则。"""
    try:
        import trafilatura

        text = trafilatura.extract(raw) or ""

        if text.strip():
            return text.strip()
    except ImportError:
        print("  [warn] 未安装 trafilatura，退回正则提取正文")

    html = (
        raw.decode("utf-8", errors="ignore")
        if isinstance(raw, bytes)
        else raw
    )

    # 关键：先解实体，否则 &lt;style&gt; 这类转义标签剥不掉
    html = html_lib.unescape(html)
    html = re.sub(
        r"(?is)<(script|style)[^>]*>.*?</\1>",
        " ",
        html,
    )
    html = re.sub(r"(?s)<[^>]+>", " ", html)
    html = re.sub(r"\s+", " ", html)

    return html.strip()


def web_search(
    query: str,
    freshness: str = "noLimit",
) -> str:
    """全网搜索，返回格式化后的结果文本。"""
    if not BOCHA_API_KEY:
        return "联网搜索不可用：未配置 BOCHA_API_KEY。"

    query = (query or "").strip()

    if not query:
        return "联网搜索失败：query 为空。"

    cache_key = f"search|{query}|{freshness}"
    cached = _cache_get(cache_key)

    if cached:
        print("  [cache] 命中缓存")
        return cached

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
        return f"联网搜索失败：{exc}"

    pages = (
        (payload.get("data") or {})
        .get("webPages", {})
        .get("value")
        or []
    )

    if not pages:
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

    return result


def fetch_page(url: str) -> str:
    """抓取网页正文。"""
    url = (url or "").strip()

    if not url.startswith(("http://", "https://")):
        return "抓取失败：url 必须以 http:// 或 https:// 开头。"

    cache_key = f"fetch|{url}"
    cached = _cache_get(cache_key)

    if cached:
        print("  [cache] 命中缓存")
        return cached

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
        return f"网页抓取失败：{exc}"

    # 传 bytes：让 trafilatura 自己判断编码，正则分支用 _decode
    text = _extract_text(resp.content)

    if not text:
        return "抓取成功，但未能提取出正文内容。"

    result = _truncate(
        f"来源: {url}\n\n{text}",
        WEB_FETCH_MAX_CHARS,
    )
    _cache_set(cache_key, result)

    return result


# ============================================================
# 测试辅助
# ============================================================

PLACEHOLDER = "sk-把你的真实Key粘贴到这里"

RESULTS: list[tuple[str, bool, str]] = []


def mask(key: str) -> str:
    if len(key) <= 10:
        return "*" * len(key)
    return f"{key[:6]}...{key[-4:]}"


def title(text: str) -> None:
    print("\n" + "=" * 60)
    print(text)
    print("=" * 60)


def record(name: str, ok: bool, note: str = "") -> None:
    RESULTS.append((name, ok, note))
    print(f"  -> {'PASS' if ok else 'FAIL'}  {note}")


def _looks_garbled(text: str) -> bool:
    """粗判正文是否提取失败：残留标签/实体/样式/乱码。"""
    bad_markers = (
        "&lt;",
        "&gt;",
        "&quot;",
        "<style",
        "<script",
        "font-size:",
        "Áô",
    )
    return any(m in text for m in bad_markers)


# ============================================================
# 测试项
# ============================================================

def test_raw_probe() -> None:
    """探测：确认 Key 有效，并打印原始返回结构。"""
    title("测试 1：原始接口探测（确认 Key 与额度）")

    try:
        resp = requests.post(
            BOCHA_API_URL,
            headers={
                "Authorization": f"Bearer {BOCHA_API_KEY}",
                "Content-Type": "application/json",
            },
            json={"query": "博查", "count": 2, "summary": True},
            timeout=WEB_SEARCH_TIMEOUT,
        )
    except Exception as exc:
        record("原始探测", False, f"请求异常：{exc}")
        return

    print(f"  HTTP 状态码：{resp.status_code}")

    if resp.status_code != 200:
        print(f"  响应体：{resp.text[:500]}")
        record("原始探测", False, f"状态码 {resp.status_code}")
        return

    payload = resp.json()
    print(f"  顶层字段：{list(payload.keys())}")

    data = payload.get("data") or {}
    print(f"  data 字段：{list(data.keys())}")

    pages = (data.get("webPages") or {}).get("value") or []
    print(f"  命中条数：{len(pages)}")

    if pages:
        print("  第一条完整结构：")
        print(
            json.dumps(pages[0], ensure_ascii=False, indent=2)[:1200]
        )

    record("原始探测", bool(pages), f"命中 {len(pages)} 条")


def test_search(query: str) -> None:
    """功能：web_search 正常返回格式化结果。"""
    title(f"测试 2：web_search 正常调用（query={query!r}）")

    result = web_search(query)

    print(result[:1500])
    print(f"\n  返回总字符数：{len(result)}")

    ok = (
        not result.startswith("联网搜索")
        and not result.startswith("未检索到")
        and "[1]" in result
    )
    record("web_search 正常调用", ok)


def test_freshness(query: str) -> None:
    """功能：freshness 参数生效。"""
    title("测试 3：freshness=oneWeek 时间过滤")

    result = web_search(query, freshness="oneWeek")

    print(result[:600])

    ok = not result.startswith("联网搜索失败")
    record("freshness 参数", ok)


def test_cache(query: str) -> None:
    """功能：第二次调用命中缓存，不再发请求。"""
    title("测试 4：缓存命中（第二次调用应不发请求）")

    web_search(query)

    start = time.time()
    result = web_search(query)
    cost = time.time() - start

    print(f"  第二次耗时：{cost:.3f}s")
    print(f"  缓存目录：{WEB_CACHE_DIR}")
    print(f"  缓存文件数：{len(list(WEB_CACHE_DIR.glob('*.json')))}")

    ok = cost < 0.5 and "[1]" in result
    record("缓存命中", ok, f"耗时 {cost:.3f}s")


def test_fetch(url: str) -> None:
    """功能：fetch_page 抓正文（断言已收紧）。"""
    title(f"测试 5：fetch_page 抓取正文（{url}）")

    result = fetch_page(url)

    print(result[:1200])
    print(f"\n  返回总字符数：{len(result)}")

    ok = (
        not result.startswith(("抓取失败", "网页抓取失败"))
        and len(result) > 200
        and not _looks_garbled(result)
    )
    record(
        "fetch_page 抓正文",
        ok,
        "" if ok else "正文含残留标签/实体/乱码",
    )


def test_bad_key() -> None:
    """异常：错误 Key 应返回 401 且被降级处理。"""
    title("测试 6：错误 Key 降级处理")

    global BOCHA_API_KEY
    real_key = BOCHA_API_KEY
    BOCHA_API_KEY = "sk-invalid-key-for-test"

    try:
        result = web_search("测试")
    finally:
        BOCHA_API_KEY = real_key

    print(f"  返回：{result[:200]}")

    ok = result.startswith("联网搜索失败")
    record("错误 Key 降级", ok)


def test_empty_query() -> None:
    """边界：空 query 不发请求。"""
    title("测试 7：空 query 边界")

    result = web_search("   ")

    print(f"  返回：{result}")

    ok = result == "联网搜索失败：query 为空。"
    record("空 query 边界", ok)


def test_bad_url() -> None:
    """边界：非法 url 不发请求。"""
    title("测试 8：非法 url 边界")

    result = fetch_page("not-a-url")

    print(f"  返回：{result}")

    ok = result.startswith("抓取失败")
    record("非法 url 边界", ok)


def test_encoding() -> None:
    """回归：中文页面解码不应出现乱码。"""
    title("测试 9：中文页面编码回归")

    url = "https://www.baidu.com"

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
        record("编码回归", False, f"请求异常：{exc}")
        return

    print(f"  响应头 encoding：{resp.encoding}")
    print(f"  嗅探 apparent_encoding：{resp.apparent_encoding}")

    text = _decode(resp)

    print(f"  解码后前 120 字：{text[:120]}")

    # 页面必然含中文，且不应出现 latin-1 误解码的典型乱码
    has_cjk = bool(re.search(r"[\u4e00-\u9fff]", text))
    garbled = "Áô" in text

    record(
        "编码回归",
        has_cjk and not garbled,
        f"含中文={has_cjk} 乱码={garbled}",
    )


def test_langchain_tool(query: str) -> None:
    """可选：验证包成 @tool 后能正常 invoke。"""
    title("测试 10：LangChain @tool 封装验证（可选）")

    try:
        from langchain_core.tools import tool
    except ImportError:
        print("  未安装 langchain_core，跳过（装上再验）")
        return

    @tool
    def web_search_tool(query: str, freshness: str = "noLimit") -> str:
        """联网搜索实时信息。

        query 必须是完整搜索词。freshness 可选 noLimit/oneDay/oneWeek。
        """
        return web_search(query, freshness)

    print("  工具 schema：")
    print(json.dumps(
        web_search_tool.args,
        ensure_ascii=False,
        indent=2,
    ))

    out = web_search_tool.invoke({"query": query})
    ok = "[1]" in out
    print(f"  invoke 返回字符数：{len(out)}")

    record("@tool 封装", ok)


# ============================================================
# 主流程
# ============================================================

def main() -> int:
    query = (
        sys.argv[1]
        if len(sys.argv) > 1
        else "2026年12月 人工智能 最新进展"
    )
    url = (
        sys.argv[2]
        if len(sys.argv) > 2
        else "http://www.chinadevelopment.com.cn/zxsd/2026/1125/2027250.shtml"
    )

    title("准备：API Key")

    key = (BOCHA_API_KEY or "").strip()

    if not key or key == PLACEHOLDER:
        print("  请先把脚本顶部的 BOCHA_API_KEY 换成你的真实 Key")
        return 1

    print(f"  Key：{mask(key)}（长度 {len(key)}）")

    try:
        import trafilatura  # noqa: F401

        print("  trafilatura：已安装")
    except ImportError:
        print("  trafilatura：未安装（正文提取质量会较差，建议 pip install trafilatura）")

    test_raw_probe()
    test_search(query)
    test_freshness(query)
    test_cache(query)
    test_fetch(url)
    test_bad_key()
    test_empty_query()
    test_bad_url()
    test_encoding()
    test_langchain_tool(query)

    title("测试汇总")

    for name, ok, note in RESULTS:
        print(f"  {'PASS' if ok else 'FAIL'}  {name}  {note}")

    failed = [n for n, ok, _ in RESULTS if not ok]
    print(f"\n  通过 {len(RESULTS) - len(failed)}/{len(RESULTS)}")

    if failed:
        print(f"  未通过：{', '.join(failed)}")
        return 1

    print("  全部通过，可以移植到 web_tools.py")
    return 0


if __name__ == "__main__":
    sys.exit(main())
