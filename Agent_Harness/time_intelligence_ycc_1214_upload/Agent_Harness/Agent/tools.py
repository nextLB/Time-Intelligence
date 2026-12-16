"""Agent 内置工具集合与默认注册表。"""

from __future__ import annotations

import json
import logging
from datetime import datetime
from pathlib import Path

from langchain_core.tools import tool

from config import (
    CONVERSATION_FILE_READ_MAX_CHARS,
    FILE_UPLOAD_MANIFEST_NAME,
    WEB_SEARCH_ENABLED,
)
from dingtalk_tools import (
    dingtalk_execute_approval_task,
    dingtalk_find_approval_form_by_name,
    dingtalk_get_approval_form_schema,
    dingtalk_get_user_detail,
    dingtalk_list_pending_approvals,
    dingtalk_list_user_visible_approval_templates,
    dingtalk_search_user_by_name,
    dingtalk_set_identity,
    dingtalk_submit_general_form,
    dingtalk_submit_test_form_one,
)
from ding_talk_class.ding_talk_approval_monitor_tools import (
    register_approval_monitor_tools,
)
from tool_runtime import current_session
from tools_registry import ToolRegistry
from web_tools import fetch_page, web_search


logger = logging.getLogger("agent_engine")


@tool
def get_current_datetime() -> str:
    """查询当前的年月日时分，例如：2026年12月24日 17:30分。"""
    now = datetime.now()

    return (
        f"{now.year}年{now.month:02d}月{now.day:02d}日 "
        f"{now.hour:02d}时{now.minute:02d}分"
    )


@tool
def run_windows_command(
    command: str,
    description: str,
    cwd: str = "",
    timeout_ms: int = 120000,
) -> str:
    """在用户当前 Windows 电脑上执行 PowerShell 命令。

    用于查看磁盘、文件、目录、进程、环境等本机信息。
    该工具由 Harness App 在用户本地执行，引擎侧不直接运行命令。

    调用时必须同时提供 description 参数：
    用一句不懂技术的用户能看懂的中文说明这条命令要做什么、
    会读取或修改什么，不要复述命令本身，不要包含 PowerShell 语法。
    例如：“查看电脑各磁盘的容量和剩余空间”。
    """
    return "client_tool_placeholder"


# ============================================================
# 会话附件读取（PDF / 图片）
# ============================================================

def _json_text(payload: dict) -> str:
    return json.dumps(payload, ensure_ascii=False)


def _conversation_files_dir():
    session = current_session.get()

    if session is None:
        return None, "当前不在会话上下文中"

    store = session.history_store

    if store is None or not session.conversation_id:
        return None, "当前会话没有附件目录"

    return store.files_dir(session.conversation_id), ""


def _read_manifest_uploads(files_dir: Path) -> list[dict]:
    manifest_path = files_dir / FILE_UPLOAD_MANIFEST_NAME

    if not manifest_path.exists():
        return []

    try:
        data = json.loads(
            manifest_path.read_text(encoding="utf-8")
        )
    except Exception:
        logger.exception("读取会话附件清单失败")
        return []

    uploads = data.get("uploads") if isinstance(data, dict) else None

    if not isinstance(uploads, list):
        return []

    return [item for item in uploads if isinstance(item, dict)]


@tool
def list_conversation_files() -> str:
    """列出当前对话已上传的附件（PDF/图片）。

    用户说“按我上传的文件/图片填表”时，先调用本工具确认文件。
    """
    files_dir, error = _conversation_files_dir()

    if error:
        return _json_text({
            "success": False,
            "message": error,
        })

    if not files_dir.exists():
        return _json_text({
            "success": True,
            "count": 0,
            "files": [],
            "message": "当前对话还没有上传附件",
        })

    uploads = _read_manifest_uploads(files_dir)

    if not uploads:
        for path in files_dir.iterdir():
            if not path.is_file():
                continue

            if path.name == FILE_UPLOAD_MANIFEST_NAME:
                continue

            suffix = path.suffix.lower()
            kind = "pdf" if suffix == ".pdf" else "image"

            if suffix not in (
                ".pdf", ".png", ".jpg", ".jpeg",
                ".webp", ".bmp", ".gif",
            ):
                kind = "file"

            uploads.append({
                "kind": kind,
                "original_name": path.name,
                "stored_name": path.name,
                "size": path.stat().st_size,
                "mime": "",
                "uploaded_at": "",
            })

    files: list[dict] = []

    for item in uploads:
        stored_name = str(item.get("stored_name") or "").strip()

        if not stored_name:
            continue

        path = files_dir / stored_name

        if not path.is_file():
            continue

        suffix = path.suffix.lower()
        kind = str(item.get("kind") or "").strip()

        if not kind:
            kind = "pdf" if suffix == ".pdf" else "image"

        files.append({
            "kind": kind,
            "name": stored_name,
            "original_name": item.get("original_name") or stored_name,
            "size": int(item.get("size") or path.stat().st_size),
            "mime": str(item.get("mime") or ""),
            "uploaded_at": str(item.get("uploaded_at") or ""),
        })

    files.sort(
        key=lambda item: item.get("uploaded_at") or "",
        reverse=True,
    )

    return _json_text({
        "success": True,
        "count": len(files),
        "files": files,
        "message": f"当前对话共有 {len(files)} 个附件",
    })


def _resolve_session_pdf(files_dir: Path, name: str) -> Path:
    safe_name = Path(str(name or "")).name
    path = (files_dir / safe_name).resolve()

    if path.parent != files_dir.resolve():
        raise ValueError("非法的附件路径")

    if not path.is_file():
        raise FileNotFoundError(f"附件不存在：{safe_name}")

    if path.suffix.lower() != ".pdf":
        raise ValueError("当前只支持读取 PDF 文件")

    return path


def _extract_pdf_text(
    path: Path,
    start_page: int,
    end_page: int,
    max_chars: int,
) -> tuple[str, int, bool]:
    try:
        from pypdf import PdfReader
    except ImportError:
        try:
            from PyPDF2 import PdfReader
        except ImportError as exc:
            raise RuntimeError(
                "未安装 PDF 解析库，请先安装 pypdf 或 PyPDF2"
            ) from exc

    reader = PdfReader(str(path))
    total_pages = len(reader.pages)

    start = max(1, int(start_page or 1))
    end = (
        total_pages
        if not end_page
        else min(total_pages, int(end_page))
    )

    if start > end:
        raise ValueError(
            f"页码范围无效：{start}-{end}，共 {total_pages} 页"
        )

    parts: list[str] = []
    used = 0
    truncated = False

    for index in range(start - 1, end):
        page_text = reader.pages[index].extract_text() or ""
        block = f"[第 {index + 1} 页]\n{page_text.strip()}"

        if used + len(block) > max_chars:
            remaining = max(0, max_chars - used)
            parts.append(block[:remaining])
            truncated = True
            break

        parts.append(block)
        used += len(block)

    return "\n\n".join(parts), total_pages, truncated


@tool
def read_conversation_file(
    file_name: str = "",
    start_page: int = 1,
    end_page: int = 0,
    max_chars: int = 0,
) -> str:
    """读取当前对话上传的 PDF 文本。

    - file_name 留空时读取最近上传的 PDF；
    - start_page/end_page 为 1 开始的页码，end_page=0 表示读到末尾；
    - 扫描件 PDF 可能提取不到文字，此时请让用户直接粘贴内容。
    """
    files_dir, error = _conversation_files_dir()

    if error:
        return _json_text({
            "success": False,
            "message": error,
        })

    if not files_dir.exists():
        return _json_text({
            "success": False,
            "message": "当前对话还没有上传附件",
        })

    name = str(file_name or "").strip()

    try:
        if not name:
            pdfs = sorted(
                files_dir.glob("*.pdf"),
                key=lambda path: path.stat().st_mtime,
                reverse=True,
            )

            if not pdfs:
                return _json_text({
                    "success": False,
                    "message": "当前对话没有 PDF 文件",
                })

            path = pdfs[0]
        else:
            path = _resolve_session_pdf(files_dir, name)
    except Exception as exc:
        return _json_text({
            "success": False,
            "message": str(exc),
        })

    if not max_chars or int(max_chars) <= 0:
        max_chars = CONVERSATION_FILE_READ_MAX_CHARS

    try:
        text, total_pages, truncated = _extract_pdf_text(
            path,
            start_page=start_page,
            end_page=end_page,
            max_chars=int(max_chars),
        )
    except Exception as exc:
        logger.exception(f"读取会话 PDF 失败：{path}")
        return _json_text({
            "success": False,
            "file_name": path.name,
            "message": f"读取 PDF 失败：{exc}",
        })

    if not text.strip():
        return _json_text({
            "success": False,
            "file_name": path.name,
            "pages": total_pages,
            "message": (
                "PDF 未提取到文字，可能是扫描件；"
                "请让用户粘贴内容。"
            ),
        })

    return _json_text({
        "success": True,
        "file_name": path.name,
        "pages": total_pages,
        "char_count": len(text),
        "truncated": truncated,
        "text": text,
    })


def create_default_registry() -> ToolRegistry:
    """创建并返回注册了全部内置工具的注册表。"""
    registry = ToolRegistry()
    registry.register(get_current_datetime, executor="local")
    registry.register(run_windows_command, executor="client")

    # 钉钉审批工具：引擎侧调用，写操作由 App 弹窗确认
    registry.register(
        dingtalk_submit_test_form_one,
        executor="local",
    )
    registry.register(
        dingtalk_list_pending_approvals,
        executor="local",
    )
    registry.register(
        dingtalk_execute_approval_task,
        executor="local",
    )
    registry.register(
        dingtalk_set_identity,
        executor="local",
    )
    registry.register(
        dingtalk_search_user_by_name,
        executor="local",
    )
    registry.register(
        dingtalk_get_user_detail,
        executor="local",
    )
    registry.register(
        dingtalk_list_user_visible_approval_templates,
        executor="local",
    )
    registry.register(
        dingtalk_get_approval_form_schema,
        executor="local",
    )
    registry.register(
        dingtalk_find_approval_form_by_name,
        executor="local",
    )
    registry.register(
        dingtalk_submit_general_form,
        executor="local",
    )

    # 会话附件：读取当前对话上传的 PDF / 图片
    registry.register(list_conversation_files, executor="local")
    registry.register(read_conversation_file, executor="local")

    # 联网工具：引擎侧直连搜索 API，不经过客户端
    if WEB_SEARCH_ENABLED:
        registry.register(web_search, executor="local")
        registry.register(fetch_page, executor="local")

    register_approval_monitor_tools(registry)

    return registry


_default_registry: ToolRegistry | None = None


def get_default_registry() -> ToolRegistry:
    """获取进程级默认注册表（首次调用时创建）。"""
    global _default_registry

    if _default_registry is None:
        _default_registry = create_default_registry()

    return _default_registry


if __name__ == "__main__":
    registry = get_default_registry()

    print("已注册工具：", registry.names())

    for name in registry.names():
        print(f"  {name}  executor={registry.executor_of(name)}")

    print(
        "当前时间：",
        registry.invoke("get_current_datetime"),
    )
