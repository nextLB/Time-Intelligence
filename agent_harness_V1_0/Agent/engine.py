"""Agent 引擎。

职责：
1. 监听 TCP 端口，等待桌面 App 连接；
2. 处理 connect / chat / disconnect / history_* 协议；
3. 为每个连接分配自增的 user_id，断开后回收复用；
4. 使用 LangChain ChatOpenAI 完成流式推理；
5. 支持按 user_id 保存与加载历史会话。

通信协议与 agent_harness/Agent 保持一致：
    - 换行分隔的 ASCII-only JSONL；
    - 每条 TCP 连接对应一个用户会话；
    - sk-key 由客户端在 connect / chat 请求中提供，后端不落盘。
"""

import heapq
import json
import logging
import socket
import sys
import threading

from config import (
    ACCEPT_TIMEOUT,
    HOST,
    MODEL,
    PORT,
    RECV_SIZE,
)

from user_session import UserSession, _send_event


logger = logging.getLogger("agent_engine")


# ============================================================
# 底层收发
# ============================================================

def _parse_request(raw_line: bytes) -> dict | None:
    """解析一行客户端请求，格式非法时返回 None。"""
    line = raw_line.decode("utf-8", errors="replace").strip()

    if not line:
        return None

    try:
        message = json.loads(line)
    except json.JSONDecodeError:
        return None

    if not isinstance(message, dict):
        return None

    event_type = message.get("type")

    if not isinstance(event_type, str) or not event_type:
        return None

    return message


# ============================================================
# Agent 引擎（TCP 服务端）
# ============================================================

class AgentEngine:
    """多用户 Agent 服务端。

    每条连接对应一个 UserSession；user_id 优先复用已释放的
    最小空闲 ID，否则自增分配。
    """

    def __init__(self, host: str = HOST, port: int = PORT):
        self.host = host
        self.port = port
        self.sessions: dict[int, UserSession] = {}
        self.allocated: set[int] = set()
        self.free_ids: list[int] = []
        self.next_id = 1
        self.lock = threading.Lock()
        self.running = False
        self.server_socket: socket.socket | None = None

    # --------------------------------------------------------
    # ID 分配与回收
    # --------------------------------------------------------

    def _allocate_id(self) -> int:
        with self.lock:
            if self.free_ids:
                user_id = heapq.heappop(self.free_ids)
            else:
                user_id = self.next_id
                self.next_id += 1

            self.allocated.add(user_id)
            return user_id

    def _release_id(self, user_id: int) -> None:
        with self.lock:
            if user_id not in self.allocated:
                return

            self.allocated.remove(user_id)
            self.sessions.pop(user_id, None)
            heapq.heappush(self.free_ids, user_id)

    # --------------------------------------------------------
    # 服务生命周期
    # --------------------------------------------------------

    def stop(self) -> None:
        self.running = False

        if self.server_socket is not None:
            try:
                self.server_socket.close()
            except OSError:
                pass

    def _watch_stdin(self) -> None:
        """控制台输入 stop / quit / exit 时停止服务。"""
        try:
            for line in sys.stdin:
                if line.strip().lower() in ("stop", "quit", "exit"):
                    logger.info("收到控制台退出指令")
                    self.stop()
                    break
        except (OSError, ValueError):
            pass

    def serve_forever(self) -> None:
        self.server_socket = socket.socket(
            socket.AF_INET,
            socket.SOCK_STREAM,
        )
        self.server_socket.setsockopt(
            socket.SOL_SOCKET,
            socket.SO_REUSEADDR,
            1,
        )
        self.server_socket.bind((self.host, self.port))
        self.server_socket.listen(128)
        self.server_socket.settimeout(ACCEPT_TIMEOUT)
        self.running = True

        logger.info(
            f"Agent 引擎已启动，监听 {self.host}:{self.port}"
        )

        watcher = threading.Thread(
            target=self._watch_stdin,
            daemon=True,
        )
        watcher.start()

        try:
            while self.running:
                try:
                    conn, addr = self.server_socket.accept()
                except socket.timeout:
                    continue
                except OSError:
                    if not self.running:
                        break
                    logger.exception("监听套接字发生异常")
                    break

                thread = threading.Thread(
                    target=self._handle_connection,
                    args=(conn, addr),
                    daemon=True,
                )
                thread.start()

        except KeyboardInterrupt:
            logger.info("收到键盘中断，准备退出")

        finally:
            self.stop()
            self._close_all_sessions()
            logger.info("Agent 引擎监听循环已退出")

    def _close_all_sessions(self) -> None:
        with self.lock:
            sessions = list(self.sessions.values())
            self.sessions.clear()
            self.allocated.clear()
            self.free_ids.clear()

        for session in sessions:
            session.close()

    # --------------------------------------------------------
    # 连接处理
    # --------------------------------------------------------

    def _handle_connection(
        self,
        conn: socket.socket,
        addr: tuple,
    ) -> None:
        session = None
        buffer = b""

        try:
            while True:
                data = conn.recv(RECV_SIZE)

                if not data:
                    break

                buffer += data

                close_connection = False

                while b"\n" in buffer:
                    line, buffer = buffer.split(b"\n", 1)

                    if not line.strip():
                        continue

                    request = _parse_request(line)

                    if request is None:
                        continue

                    request_type = request.get("type")

                    if request_type == "connect":
                        session = self._handle_connect(
                            conn,
                            addr,
                            request,
                            session,
                        )

                    elif request_type == "chat":
                        self._handle_chat(conn, request, session)

                    elif request_type == "history_list":
                        self._handle_history_list(
                            conn,
                            request,
                            session,
                        )

                    elif request_type == "history_load":
                        self._handle_history_load(
                            conn,
                            request,
                            session,
                        )

                    elif request_type == "history_new":
                        self._handle_history_new(
                            conn,
                            request,
                            session,
                        )

                    elif request_type == "history_save":
                        self._handle_history_save(
                            conn,
                            request,
                            session,
                        )

                    elif request_type == "disconnect":
                        if self._handle_disconnect(conn, session):
                            session = None
                            close_connection = True
                            break

                    else:
                        _send_event(
                            conn,
                            {
                                "type": "error",
                                "message": "未知请求类型",
                            },
                        )

                if close_connection:
                    break

        except OSError:
            pass

        except Exception:
            logger.exception("处理客户端连接时发生异常")

        finally:
            if session is not None:
                user_id = session.user_id
                session.save_current_conversation()
                session.close()
                self._release_id(user_id)
                logger.info(
                    f"user_id={user_id} 连接断开，ID 已回收"
                )

            try:
                conn.close()
            except OSError:
                pass

    def _handle_connect(
        self,
        conn: socket.socket,
        addr: tuple,
        request: dict,
        session: UserSession | None,
    ) -> UserSession | None:
        if session is not None:
            _send_event(
                conn,
                {
                    "type": "connect_failed",
                    "message": "当前连接已经分配过 ID",
                },
            )
            return session

        sk_key = request.get("sk-key")

        if not isinstance(sk_key, str) or not sk_key.strip():
            _send_event(
                conn,
                {
                    "type": "connect_failed",
                    "message": "sk-key 为空",
                },
            )
            return None

        model = request.get("model")

        if not isinstance(model, str) or not model.strip():
            model = MODEL
        else:
            model = model.strip()

        user_id = None

        try:
            user_id = self._allocate_id()
            new_session = UserSession(
                user_id,
                sk_key.strip(),
                conn,
                model,
            )
        except Exception as exc:
            logger.exception("创建用户会话失败")

            if user_id is not None:
                self._release_id(user_id)

            _send_event(
                conn,
                {
                    "type": "connect_failed",
                    "message": str(exc),
                },
            )
            return None

        with self.lock:
            self.sessions[user_id] = new_session

        logger.info(
            f"user_id={user_id} model={model} 已连接，addr={addr}"
        )

        _send_event(
            conn,
            {
                "type": "connected",
                "user_id": user_id,
                "model": model,
                "conversation_id": new_session.conversation_id,
                "title": new_session.conversation_title,
            },
        )

        try:
            conversations = new_session.list_history()
            new_session.send({
                "type": "history_list_result",
                "conversations": conversations,
            })
        except Exception:
            logger.exception(
                f"user_id={user_id} 读取历史会话列表失败"
            )
            new_session.send({
                "type": "history_error",
                "message": "读取历史会话列表失败",
            })

        return new_session

    def _handle_chat(
        self,
        conn: socket.socket,
        request: dict,
        session: UserSession | None,
    ) -> None:
        if session is None:
            _send_event(
                conn,
                {
                    "type": "error",
                    "message": "尚未建立连接",
                },
            )
            return

        user_id = request.get("user_id")
        sk_key = request.get("sk-key")

        if user_id != session.user_id or sk_key != session.sk_key:
            _send_event(
                conn,
                {
                    "type": "error",
                    "user_id": session.user_id,
                    "message": "身份校验失败",
                },
            )
            return

        text = request.get("text")

        if not isinstance(text, str) or not text.strip():
            _send_event(
                conn,
                {
                    "type": "error",
                    "user_id": session.user_id,
                    "message": "text 为空",
                },
            )
            return

        session.handle_chat(text.strip())

    # --------------------------------------------------------
    # 历史会话请求
    # --------------------------------------------------------

    def _check_identity(
        self,
        conn: socket.socket,
        request: dict,
        session: UserSession | None,
    ) -> bool:
        """校验会话与身份，失败时发送错误事件。"""
        if session is None:
            _send_event(
                conn,
                {
                    "type": "error",
                    "message": "尚未建立连接",
                },
            )
            return False

        user_id = request.get("user_id")
        sk_key = request.get("sk-key")

        if user_id != session.user_id or sk_key != session.sk_key:
            session.send({
                "type": "error",
                "message": "身份校验失败",
            })
            return False

        return True

    def _handle_history_list(
        self,
        conn: socket.socket,
        request: dict,
        session: UserSession | None,
    ) -> None:
        if not self._check_identity(conn, request, session):
            return

        try:
            conversations = session.list_history()
        except Exception:
            logger.exception(
                f"user_id={session.user_id} 读取历史列表失败"
            )
            session.send({
                "type": "history_error",
                "message": "读取历史会话列表失败",
            })
            return

        session.send({
            "type": "history_list_result",
            "conversations": conversations,
        })

    def _handle_history_load(
        self,
        conn: socket.socket,
        request: dict,
        session: UserSession | None,
    ) -> None:
        if not self._check_identity(conn, request, session):
            return

        conversation_id = request.get("conversation_id")

        if (
            not isinstance(conversation_id, str)
            or not conversation_id.strip()
        ):
            session.send({
                "type": "history_error",
                "message": "conversation_id 为空",
            })
            return

        conversation_id = conversation_id.strip()

        try:
            payload = session.load_conversation(conversation_id)
        except Exception as exc:
            logger.exception(
                f"user_id={session.user_id} 加载会话失败："
                f"{conversation_id}"
            )
            session.send({
                "type": "history_error",
                "message": str(exc),
            })
            return

        logger.info(
            f"user_id={session.user_id} 已加载会话 "
            f"{conversation_id}"
        )

        session.send({
            "type": "history_loaded",
            **payload,
        })

    def _handle_history_new(
        self,
        conn: socket.socket,
        request: dict,
        session: UserSession | None,
    ) -> None:
        if not self._check_identity(conn, request, session):
            return

        try:
            payload = session.new_conversation()
        except Exception as exc:
            logger.exception(
                f"user_id={session.user_id} 新建会话失败"
            )
            session.send({
                "type": "history_error",
                "message": str(exc),
            })
            return

        logger.info(
            f"user_id={session.user_id} 已新建会话 "
            f"{payload.get('conversation_id')}"
        )

        session.send({
            "type": "history_loaded",
            **payload,
        })

    def _handle_history_save(
        self,
        conn: socket.socket,
        request: dict,
        session: UserSession | None,
    ) -> None:
        if not self._check_identity(conn, request, session):
            return

        if session.history_store is None:
            session.send({
                "type": "history_error",
                "message": "历史会话功能未启用",
            })
            return

        summary = session.conversation_summary()

        if summary.get("message_count", 0) <= 0:
            session.send({
                "type": "history_error",
                "message": "当前对话为空，暂无可保存内容",
            })
            return

        try:
            session.save_current_conversation(
                strict=True,
                force=True,
            )
        except Exception as exc:
            logger.exception(
                f"user_id={session.user_id} 手动保存会话失败"
            )
            session.send({
                "type": "history_error",
                "message": str(exc),
            })
            return

        session.send({
            "type": "history_saved",
            "conversation": session.conversation_summary(),
        })

    def _handle_disconnect(
        self,
        conn: socket.socket,
        session: UserSession | None,
    ) -> bool:
        """处理主动断开，返回是否应关闭当前 TCP 连接。"""
        if session is None:
            return False

        user_id = session.user_id

        _send_event(
            conn,
            {
                "type": "disconnected",
                "user_id": user_id,
            },
        )

        session.save_current_conversation()
        session.close()
        self._release_id(user_id)

        logger.info(
            f"user_id={user_id} 主动断开，ID 已回收"
        )

        return True
