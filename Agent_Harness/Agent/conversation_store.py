"""历史会话文件存储。

每个账号对应一个独立目录：HISTORY_ROOT_DIR / storage_key，
目录内每个会话保存为一个 JSON 文件，文件名即 conversation_id。
"""

import json
import logging
import os
import re
import shutil
import uuid
from datetime import datetime
from pathlib import Path

from config import (
    FILE_UPLOAD_FILES_SUFFIX,
    FILE_UPLOAD_TMP_DIR_NAME,
)


logger = logging.getLogger("agent_engine")


_CONVERSATION_ID_PATTERN = re.compile(r"^conv_[0-9A-Za-z_]+$")


def _now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


class ConversationStore:
    """负责单个账号的历史会话文件读写。"""

    def __init__(self, root_dir: Path, storage_key: str):
        self.root_dir = Path(root_dir)
        self.storage_key = storage_key

        if (
            not isinstance(storage_key, str)
            or not storage_key
            or "/" in storage_key
            or "\\" in storage_key
            or ".." in storage_key
        ):
            raise ValueError("非法的历史会话存储键")

        self.user_dir = self.root_dir / storage_key

    # --------------------------------------------------------
    # 目录与 ID
    # --------------------------------------------------------

    def ensure_user_dir(self) -> None:
        """确保当前用户的历史目录存在。"""
        self.user_dir.mkdir(parents=True, exist_ok=True)

    def new_conversation_id(self) -> str:
        """生成新的会话 ID。"""
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        return f"conv_{stamp}_{uuid.uuid4().hex[:8]}"

    def files_dir(self, conversation_id: str) -> Path:
        """返回会话对应的 .files 目录（可能尚未创建）。"""
        path = self._conversation_path(conversation_id)
        return path.with_name(
            path.stem + FILE_UPLOAD_FILES_SUFFIX
        )

    def upload_tmp_dir(self) -> Path:
        """当前用户的文件上传临时目录。"""
        self.ensure_user_dir()
        return self.user_dir / FILE_UPLOAD_TMP_DIR_NAME

    # --------------------------------------------------------
    # 列表 / 加载 / 保存
    # --------------------------------------------------------

    def list_conversations(self) -> list[dict]:
        """扫描当前用户目录，返回按更新时间倒序的会话摘要。"""
        self.ensure_user_dir()

        summaries: list[dict] = []

        for path in self.user_dir.glob("conv_*.json"):
            if not _CONVERSATION_ID_PATTERN.fullmatch(path.stem):
                logger.warning(f"忽略非法会话文件名：{path.name}")
                continue

            try:
                data = self._read(path)
            except Exception:
                logger.exception(f"读取会话文件失败：{path}")
                continue

            if not isinstance(data, dict):
                logger.warning(f"忽略非对象会话文件：{path}")
                continue

            messages = data.get("messages")

            if not isinstance(messages, list):
                messages = []

            summaries.append({
                "conversation_id": path.stem,
                "title": data.get("title") or "新对话",
                "created_at": data.get("created_at") or "",
                "updated_at": data.get("updated_at") or "",
                "message_count": len(messages),
            })

        summaries.sort(
            key=lambda item: item.get("updated_at", ""),
            reverse=True,
        )

        return summaries

    def load_conversation(self, conversation_id: str) -> dict:
        """读取指定会话文件，返回磁盘中的原始数据。"""
        path = self._conversation_path(conversation_id)

        if not path.exists():
            raise FileNotFoundError(f"会话不存在：{conversation_id}")

        data = self._read(path)

        if not isinstance(data, dict):
            raise ValueError("会话文件格式不正确")

        messages = data.get("messages")

        if not isinstance(messages, list):
            raise ValueError("会话文件缺少 messages")

        return {
            "conversation_id": path.stem,
            "title": data.get("title") or "新对话",
            "created_at": data.get("created_at") or "",
            "updated_at": data.get("updated_at") or "",
            "model": data.get("model") or "",
            "messages": [
                message
                for message in messages
                if isinstance(message, dict)
            ],
        }

    def delete_conversation(self, conversation_id: str) -> None:
        """删除会话文件及对应的 .files 附件目录。"""
        path = self._conversation_path(conversation_id)
        files_dir = path.with_name(
            path.stem + FILE_UPLOAD_FILES_SUFFIX
        )
        tmp_path = path.with_name(path.name + ".tmp")

        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass

        if not path.exists():
            # 即使 JSON 不存在，也尽量清掉可能残留的附件目录
            self._remove_files_dir(files_dir)
            raise FileNotFoundError(
                f"会话不存在：{conversation_id}"
            )

        path.unlink()
        self._remove_files_dir(files_dir)

    @staticmethod
    def _remove_files_dir(files_dir: Path) -> None:
        if not files_dir.exists():
            return

        try:
            shutil.rmtree(files_dir)
        except OSError:
            logger.warning(
                f"删除会话附件目录失败：{files_dir}",
                exc_info=True,
            )

    def save_conversation(
        self,
        conversation_id: str,
        title: str,
        created_at: str,
        model: str,
        messages: list[dict],
    ) -> dict:
        """原子写入一个会话文件，返回最新摘要。"""
        path = self._conversation_path(conversation_id)

        self.ensure_user_dir()

        updated_at = _now_iso()

        data = {
            "schema_version": 1,
            "conversation_id": conversation_id,
            "title": title,
            "created_at": created_at,
            "updated_at": updated_at,
            "model": model,
            "messages": messages,
        }

        tmp_path = path.with_name(path.name + ".tmp")

        try:
            tmp_path.write_text(
                json.dumps(data, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            os.replace(tmp_path, path)
        finally:
            if tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass

        return {
            "conversation_id": conversation_id,
            "title": title,
            "created_at": created_at,
            "updated_at": updated_at,
            "message_count": len(messages),
        }

    # --------------------------------------------------------
    # 内部工具
    # --------------------------------------------------------

    @staticmethod
    def _read(path: Path) -> dict:
        return json.loads(path.read_text(encoding="utf-8"))

    def _conversation_path(self, conversation_id: str) -> Path:
        """校验会话 ID 并返回安全的文件路径。"""
        if (
            not isinstance(conversation_id, str)
            or not _CONVERSATION_ID_PATTERN.fullmatch(conversation_id)
        ):
            raise ValueError("非法的会话 ID")

        user_dir = self.user_dir.resolve()
        path = (user_dir / f"{conversation_id}.json").resolve()

        if path.parent != user_dir:
            raise ValueError("非法的会话路径")

        return path
