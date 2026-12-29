"""文件接收：文档附件按分片接收并保存到会话 .files 目录。

支持 PDF / TXT / CSV / DOCX / PPTX / XLSX / XLS；只负责文件接收与落盘，
不进入 LangGraph、不调用大模型。
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import re
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import BinaryIO

from config import (
    FILE_UPLOAD_ALLOWED_EXTS,
    FILE_UPLOAD_CHUNK_BYTES,
    FILE_UPLOAD_ENABLED,
    FILE_UPLOAD_IDLE_TIMEOUT,
    FILE_UPLOAD_MANIFEST_NAME,
    FILE_UPLOAD_MAX_BYTES,
)


logger = logging.getLogger("agent_engine")


_UPLOAD_ID_PATTERN = re.compile(r"^up_[0-9A-Za-z_-]{8,80}$")
_INVALID_NAME_PATTERN = re.compile(r'[\\/:*?"<>|\x00-\x1f]')
_WINDOWS_RESERVED_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}
_MAX_FILENAME_CHARS = 120

_IMAGE_SUFFIXES = {
    ".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif",
}

_IMAGE_MIME_SUFFIX = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/webp": ".webp",
    "image/bmp": ".bmp",
    "image/gif": ".gif",
}

# 图片保存和文档上传完成可能在不同线程同时写 manifest
_manifest_lock = threading.Lock()

_ZIP_MAGIC = b"PK\x03\x04"
_OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"


class FileReceiveError(Exception):
    """文件接收业务错误，message 可直接回传客户端。"""


def sanitize_filename(name: str) -> str:
    """把客户端文件名转成安全文件名（只保留 basename）。"""
    raw = str(name or "").strip()

    # 同时兼容 Windows 反斜杠和 POSIX 斜杠
    raw = raw.replace("\\", "/").rsplit("/", 1)[-1]
    raw = _INVALID_NAME_PATTERN.sub("_", raw).strip().rstrip(". ")

    if not raw or raw in (".", ".."):
        raw = "upload"

    if Path(raw).stem.upper() in _WINDOWS_RESERVED_NAMES:
        raw = "_" + raw

    if len(raw) > _MAX_FILENAME_CHARS:
        stem = Path(raw).stem
        suffix = Path(raw).suffix
        keep = max(1, _MAX_FILENAME_CHARS - len(suffix))
        raw = stem[:keep] + suffix

    return raw


def _unique_path(directory: Path, filename: str) -> Path:
    """重名时追加 (1)/(2)...，不覆盖已有文件。"""
    candidate = directory / filename

    if not candidate.exists():
        return candidate

    stem = candidate.stem
    suffix = candidate.suffix

    for index in range(1, 1000):
        candidate = directory / f"{stem} ({index}){suffix}"
        if not candidate.exists():
            return candidate

    raise FileReceiveError("同名文件过多，无法保存")


def _now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _is_valid_file_content(suffix: str, prefix: bytes) -> bool:
    """按后缀校验文件头，防止客户端伪造扩展名。"""
    suffix = (suffix or "").lower()

    if suffix == ".pdf":
        return b"%PDF-" in prefix

    if suffix in (".docx", ".pptx", ".xlsx"):
        return prefix.startswith(_ZIP_MAGIC)

    if suffix == ".xls":
        # 老格式是 OLE 复合文档；有些 .xls 实际是改名的 .xlsx（zip）
        return (
            prefix.startswith(_OLE_MAGIC)
            or prefix.startswith(_ZIP_MAGIC)
        )

    if suffix in (".txt", ".csv"):
        # 文本文件无固定魔数；UTF-16 含 NUL 字节，按 BOM 放行
        if prefix.startswith((b"\xff\xfe", b"\xfe\xff")):
            return True
        return b"\x00" not in prefix

    return False


def _allowed_exts_text() -> str:
    """返回给用户看的支持格式列表，例如 PDF/TXT/DOCX。"""
    return "/".join(
        ext.lstrip(".").upper() for ext in FILE_UPLOAD_ALLOWED_EXTS
    )


@dataclass
class _ActiveUpload:
    upload_id: str
    conversation_id: str
    file_name: str
    stored_name: str
    declared_size: int
    mime: str
    temp_path: Path
    final_dir: Path
    chunk_size: int
    handle: BinaryIO | None
    received: int = 0
    next_index: int = 0
    sha256: "hashlib._Hash" = field(default_factory=hashlib.sha256)
    prefix: bytes = b""
    last_activity: float = field(default_factory=time.monotonic)


class FileReceiveManager:
    """单个 UserSession 的文件接收状态机。

    同一会话同一时间只允许一个上传；失败时抛 FileReceiveError，
    由 engine 转成 file_upload_error 事件。
    """

    def __init__(self, session):
        self.session = session
        self._lock = threading.Lock()
        self._active: _ActiveUpload | None = None

    @property
    def has_active_upload(self) -> bool:
        with self._lock:
            return self._active is not None

    @property
    def active_upload_id(self) -> str:
        with self._lock:
            return self._active.upload_id if self._active else ""

    # --------------------------------------------------------
    # 开始 / 分片 / 结束 / 取消
    # --------------------------------------------------------

    def begin(
        self,
        upload_id: str,
        file_name: str,
        file_size,
        mime: str,
        conversation_id: str,
    ) -> dict:
        if not FILE_UPLOAD_ENABLED:
            raise FileReceiveError("文件上传功能未启用")

        upload_id = str(upload_id or "").strip()

        if not _UPLOAD_ID_PATTERN.fullmatch(upload_id):
            raise FileReceiveError("upload_id 非法")

        store = self.session.history_store

        if store is None:
            raise FileReceiveError(
                "历史会话功能未启用，暂不能上传文件"
            )

        current_id = str(self.session.conversation_id or "")

        if not current_id:
            raise FileReceiveError(
                "当前会话未初始化，暂不能上传文件"
            )

        conversation_id = str(conversation_id or "").strip()

        if conversation_id and conversation_id != current_id:
            raise FileReceiveError("会话已切换，请重新上传")

        try:
            file_size = int(file_size)
        except (TypeError, ValueError, OverflowError):
            raise FileReceiveError("file_size 必须是整数")

        if file_size <= 0:
            raise FileReceiveError("文件不能为空")

        if file_size > FILE_UPLOAD_MAX_BYTES:
            max_mb = FILE_UPLOAD_MAX_BYTES / (1024 * 1024)
            raise FileReceiveError(
                f"文件超过 {max_mb:.0f}MB 限制"
            )

        safe_name = sanitize_filename(file_name)
        suffix = Path(safe_name).suffix.lower()

        if suffix not in FILE_UPLOAD_ALLOWED_EXTS:
            raise FileReceiveError(
                f"暂不支持该文件类型：{suffix or '无扩展名'}，"
                f"仅支持 {_allowed_exts_text()}"
            )

        try:
            final_dir = store.files_dir(current_id)
        except ValueError as exc:
            raise FileReceiveError(str(exc))

        chunk_size = max(1, int(FILE_UPLOAD_CHUNK_BYTES))

        with self._lock:
            if self._active is not None:
                idle = time.monotonic() - self._active.last_activity

                if idle > FILE_UPLOAD_IDLE_TIMEOUT:
                    self._abort_locked("上传空闲超时")
                else:
                    raise FileReceiveError(
                        "当前已有文件正在上传"
                    )

            try:
                tmp_dir = store.upload_tmp_dir()
                tmp_dir.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise FileReceiveError(
                    f"创建上传目录失败：{exc}"
                )

            self._cleanup_stale_parts(tmp_dir)

            temp_path = tmp_dir / f"{upload_id}.part"

            try:
                handle = open(temp_path, "wb")
            except OSError as exc:
                logger.exception("创建上传临时文件失败")
                raise FileReceiveError(
                    f"创建临时文件失败：{exc}"
                )

            self._active = _ActiveUpload(
                upload_id=upload_id,
                conversation_id=current_id,
                file_name=str(file_name or ""),
                stored_name=safe_name,
                declared_size=file_size,
                mime=str(mime or "application/octet-stream"),
                temp_path=temp_path,
                final_dir=final_dir,
                chunk_size=chunk_size,
                handle=handle,
            )

        logger.info(
            "文件接收开始 "
            f"user_id={self.session.user_id} "
            f"upload_id={upload_id} "
            f"file={safe_name!r} size={file_size} "
            f"conversation_id={current_id}"
        )

        return {
            "upload_id": upload_id,
            "chunk_size": chunk_size,
            "file_name": safe_name,
            "file_size": file_size,
        }

    def write_chunk(
        self,
        upload_id: str,
        index,
        data_b64,
    ) -> dict:
        try:
            index = int(index)
        except (TypeError, ValueError, OverflowError):
            raise FileReceiveError("分片序号必须是整数")

        if not isinstance(data_b64, str) or not data_b64:
            raise FileReceiveError("分片数据为空")

        # Base64 长度约为原始大小的 4/3，这里先做上限预检，
        # 避免超大字符串在解码前就占用过多内存。
        max_b64_len = max(1, int(FILE_UPLOAD_CHUNK_BYTES)) * 2

        if len(data_b64) > max_b64_len:
            raise FileReceiveError("分片超过大小限制")

        try:
            chunk = base64.b64decode(data_b64, validate=True)
        except Exception:
            raise FileReceiveError("分片 Base64 解码失败")

        if not chunk:
            raise FileReceiveError("分片内容为空")

        with self._lock:
            state = self._require_active(upload_id)

            if len(chunk) > state.chunk_size:
                raise FileReceiveError("分片超过大小限制")

            if (
                time.monotonic() - state.last_activity
                > FILE_UPLOAD_IDLE_TIMEOUT
            ):
                self._abort_locked("上传空闲超时")
                raise FileReceiveError("上传超时，请重新上传")

            if index != state.next_index:
                self._abort_locked("分片序号不连续")
                raise FileReceiveError(
                    "分片序号不连续，请重新上传"
                )

            if state.received + len(chunk) > state.declared_size:
                self._abort_locked("接收内容超过声明大小")
                raise FileReceiveError(
                    "接收内容超过声明大小"
                )

            if state.handle is None:
                self._abort_locked("上传状态异常")
                raise FileReceiveError(
                    "上传状态异常，请重新上传"
                )

            try:
                state.handle.write(chunk)
            except OSError as exc:
                self._abort_locked("写入临时文件失败")
                raise FileReceiveError(
                    f"写入临时文件失败：{exc}"
                )

            state.sha256.update(chunk)
            state.received += len(chunk)
            state.next_index += 1
            state.last_activity = time.monotonic()

            if len(state.prefix) < 1024:
                state.prefix += chunk[: 1024 - len(state.prefix)]

            return {
                "upload_id": upload_id,
                "index": index,
                "received": state.received,
                "total": state.declared_size,
            }

    def finish(self, upload_id: str, sha256: str = "") -> dict:
        with self._lock:
            state = self._require_active(upload_id)

            if state.received != state.declared_size:
                self._abort_locked("文件大小不完整")
                raise FileReceiveError(
                    "文件接收不完整："
                    f"{state.received}/{state.declared_size}"
                )

            suffix = Path(state.stored_name).suffix.lower()

            if not _is_valid_file_content(suffix, state.prefix):
                label = suffix.lstrip(".").upper() or "文件"
                self._abort_locked(f"不是有效的 {label} 文件")
                raise FileReceiveError(f"不是有效的 {label} 文件")

            digest = state.sha256.hexdigest()
            expected = str(sha256 or "").strip().lower()

            if expected and expected != digest:
                self._abort_locked("SHA-256 校验失败")
                raise FileReceiveError(
                    "文件校验失败，内容可能已损坏"
                )

            if state.handle is None:
                self._abort_locked("上传状态异常")
                raise FileReceiveError(
                    "上传状态异常，请重新上传"
                )

            try:
                state.handle.flush()
                os.fsync(state.handle.fileno())
                state.handle.close()
            except OSError as exc:
                self._abort_locked("关闭临时文件失败")
                raise FileReceiveError(f"保存文件失败：{exc}")

            state.handle = None

            try:
                state.final_dir.mkdir(parents=True, exist_ok=True)
                final_path = _unique_path(
                    state.final_dir,
                    state.stored_name,
                )
                os.replace(state.temp_path, final_path)
            except (OSError, FileReceiveError) as exc:
                self._abort_locked("移动文件到会话目录失败")
                raise FileReceiveError(f"保存文件失败：{exc}")

            stored_name = final_path.name

            try:
                self._append_manifest(
                    state.final_dir,
                    {
                        "kind": suffix.lstrip("."),
                        "upload_id": state.upload_id,
                        "original_name": state.file_name,
                        "stored_name": stored_name,
                        "size": state.declared_size,
                        "mime": state.mime,
                        "sha256": digest,
                        "uploaded_at": _now_iso(),
                    },
                )
            except Exception:
                logger.exception(
                    "写入文件清单失败 "
                    f"user_id={self.session.user_id} "
                    f"upload_id={state.upload_id}"
                )

            self._active = None

        # 登记刚上传完成的文件：下一轮推理会以临时 SystemMessage
        # 提醒模型优先读取这些新附件（不写入永久历史）。
        try:
            self.session.note_uploaded_file(
                file_name=state.file_name or state.stored_name,
                stored_name=stored_name,
                size=state.declared_size,
            )
        except Exception:
            logger.exception(
                "登记新上传文件提示失败 "
                f"user_id={self.session.user_id} "
                f"upload_id={state.upload_id}"
            )

        logger.info(
            "文件接收完成 "
            f"user_id={self.session.user_id} "
            f"upload_id={upload_id} "
            f"stored_name={stored_name!r} "
            f"size={state.declared_size}"
        )

        return {
            "upload_id": upload_id,
            "file_name": state.stored_name,
            "stored_name": stored_name,
            "size": state.declared_size,
            "sha256": digest,
        }

    def cancel(self, upload_id: str) -> dict:
        with self._lock:
            state = self._active

            if state is None:
                return {
                    "upload_id": upload_id,
                    "message": "没有正在进行的上传",
                }

            if str(upload_id or "").strip() != state.upload_id:
                raise FileReceiveError("upload_id 不匹配")

            self._abort_locked("用户取消上传")

        logger.info(
            "文件接收已取消 "
            f"user_id={self.session.user_id} "
            f"upload_id={upload_id}"
        )

        return {
            "upload_id": upload_id,
            "message": "文件上传已取消",
        }

    def abort(self, reason: str) -> None:
        """会话关闭 / 断线时清理临时文件，不发送事件。"""
        with self._lock:
            if self._active is not None:
                self._abort_locked(reason)

    # --------------------------------------------------------
    # 内部工具
    # --------------------------------------------------------

    def _require_active(self, upload_id: str) -> _ActiveUpload:
        state = self._active

        if state is None:
            raise FileReceiveError("没有正在进行的上传")

        if str(upload_id or "").strip() != state.upload_id:
            raise FileReceiveError("upload_id 不匹配")

        return state

    def _abort_locked(self, reason: str) -> None:
        state = self._active
        self._active = None

        if state is None:
            return

        if state.handle is not None:
            try:
                state.handle.close()
            except OSError:
                pass

        try:
            if state.temp_path.exists():
                state.temp_path.unlink()
        except OSError:
            logger.warning(
                f"删除上传临时文件失败：{state.temp_path}",
                exc_info=True,
            )

        # 只清理空目录；已有其他附件时 rmdir 会失败，忽略即可。
        try:
            if state.final_dir.exists():
                state.final_dir.rmdir()
        except OSError:
            pass

        logger.info(
            "文件接收中止 "
            f"user_id={self.session.user_id} "
            f"upload_id={state.upload_id} "
            f"reason={reason}"
        )

    @staticmethod
    def _cleanup_stale_parts(tmp_dir: Path) -> None:
        """清理 24 小时前未完成的临时分片。"""
        cutoff = time.time() - 24 * 60 * 60

        try:
            for path in tmp_dir.glob("*.part"):
                try:
                    if path.stat().st_mtime < cutoff:
                        path.unlink()
                except OSError:
                    continue
        except OSError:
            pass

    @staticmethod
    def _append_manifest(files_dir: Path, record: dict) -> None:
        with _manifest_lock:
            manifest_path = files_dir / FILE_UPLOAD_MANIFEST_NAME
            data: dict = {"uploads": []}

            if manifest_path.exists():
                try:
                    raw = json.loads(
                        manifest_path.read_text(encoding="utf-8")
                    )
                    if isinstance(raw, dict):
                        data = raw
                except Exception:
                    logger.warning(
                        f"读取文件清单失败，将重建：{manifest_path}",
                        exc_info=True,
                    )

            uploads = data.get("uploads")

            if not isinstance(uploads, list):
                uploads = []

            uploads.append(record)
            data["uploads"] = uploads

            tmp_path = manifest_path.with_name(
                manifest_path.name + ".tmp"
            )

            try:
                tmp_path.write_text(
                    json.dumps(
                        data,
                        ensure_ascii=False,
                        indent=2,
                    ),
                    encoding="utf-8",
                )
                os.replace(tmp_path, manifest_path)
            finally:
                if tmp_path.exists():
                    try:
                        tmp_path.unlink()
                    except OSError:
                        pass


def save_image_attachment(
    files_dir: Path,
    file_name: str,
    mime: str,
    data: bytes,
) -> dict:
    """把 App 传来的图片保存到会话 .files，并写入 manifest。"""
    if not data:
        raise FileReceiveError("图片内容为空")

    safe_name = sanitize_filename(file_name or "image")
    suffix = Path(safe_name).suffix.lower()

    if suffix not in _IMAGE_SUFFIXES:
        suffix = _IMAGE_MIME_SUFFIX.get(
            str(mime or "").lower(),
            ".png",
        )
        safe_name = Path(safe_name).stem + suffix

    files_dir.mkdir(parents=True, exist_ok=True)
    final_path = _unique_path(files_dir, safe_name)
    final_path.write_bytes(data)

    record = {
        "kind": "image",
        "original_name": file_name or final_path.name,
        "stored_name": final_path.name,
        "size": len(data),
        "mime": str(mime or ""),
        "uploaded_at": _now_iso(),
    }

    FileReceiveManager._append_manifest(files_dir, record)
    return record
