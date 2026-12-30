"""Agent 引擎。

职责：
1. 监听 TCP 端口，等待桌面 App 连接；
2. 处理账号注册 / 登录、connect / chat / disconnect / history_* 协议；
3. 为每个模型会话分配自增的 user_id，断开后回收复用；
4. 使用 LangChain ChatOpenAI 完成流式推理；
5. 账号登录后按账号保存与加载历史会话。

通信协议与 agent_harness/Agent 保持一致：
    - 换行分隔的 ASCII-only JSONL；
    - 每条 TCP 连接对应一个客户端；
    - 先登录账号，再发 connect 建立模型会话；
    - sk-key 由客户端在 connect / chat 请求中提供，后端不落盘。
"""

import base64
import heapq
import json
import logging
import socket
import sys
import threading

from account_store import AccountStore
from auth_service import AuthError, AuthService
from config import (
    ACCEPT_TIMEOUT,
    ACCOUNT_DB_PATH,
    EMAIL_CODE_HOURLY_LIMIT,
    EMAIL_CODE_MAX_ATTEMPTS,
    EMAIL_CODE_PEPPER,
    EMAIL_CODE_RESEND_SECONDS,
    EMAIL_CODE_TTL_SECONDS,
    HISTORY_ROOT_DIR,
    HOST,
    MODEL,
    MULTIMODAL_INFER_ENABLED,
    MULTIMODAL_MAX_IMAGE_BYTES,
    MULTIMODAL_MAX_IMAGES,
    MULTIMODAL_MAX_TOTAL_BYTES,
    PORT,
    RECV_SIZE,
    SMTP_AUTH_CODE,
    SMTP_FROM,
    SMTP_HOST,
    SMTP_PORT,
    SMTP_TIMEOUT,
    SMTP_USE_SSL,
    SMTP_USER,
)
from conversation_store import ConversationStore
from email_sender import EmailSender
from file_receive import FileReceiveError
from rag_lazy import start_rag_prewarm, stop_rag
from user_session import UserSession


logger = logging.getLogger("agent_engine")


# ============================================================
# 底层收发
# ============================================================

def _send_event(conn: socket.socket, event: dict) -> None:
    """发送一条 ASCII-only JSONL 事件。"""
    payload = json.dumps(
        event,
        ensure_ascii=True,
        separators=(",", ":"),
    )
    conn.sendall(payload.encode("ascii") + b"\n")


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
        self.auth = self._build_auth_service()

        # 账号在线占用：account_id -> connection_id
        self.next_connection_id = 1
        self.active_accounts: dict[int, int] = {}
        self.connection_accounts: dict[int, int] = {}
        self.account_lock = threading.Lock()

    # --------------------------------------------------------
    # 账号服务
    # --------------------------------------------------------

    def _build_auth_service(self) -> AuthService | None:
        """初始化账号存储与 SMTP 发送器；失败时禁用账号功能。"""
        try:
            store = AccountStore(ACCOUNT_DB_PATH)
            sender = EmailSender(
                host=SMTP_HOST,
                port=SMTP_PORT,
                use_ssl=SMTP_USE_SSL,
                user=SMTP_USER,
                auth_code=SMTP_AUTH_CODE,
                from_addr=SMTP_FROM,
                timeout=SMTP_TIMEOUT,
            )

            return AuthService(
                store=store,
                sender=sender,
                code_ttl_seconds=EMAIL_CODE_TTL_SECONDS,
                code_resend_seconds=EMAIL_CODE_RESEND_SECONDS,
                code_hourly_limit=EMAIL_CODE_HOURLY_LIMIT,
                code_max_attempts=EMAIL_CODE_MAX_ATTEMPTS,
                code_pepper=EMAIL_CODE_PEPPER,
            )
        except Exception:
            logger.exception("初始化账号服务失败")
            return None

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
    # 发送回调
    # --------------------------------------------------------

    def _make_sender(
        self,
        conn: socket.socket,
        user_id: int,
    ):
        lock = threading.Lock()

        def sender(event: dict) -> bool:
            payload = dict(event)
            payload["user_id"] = user_id

            with lock:
                try:
                    _send_event(conn, payload)
                    return True
                except Exception:
                    return False

        return sender

    # --------------------------------------------------------
    # 账号在线占用
    # --------------------------------------------------------

    def _allocate_connection_id(self) -> int:
        with self.account_lock:
            connection_id = self.next_connection_id
            self.next_connection_id += 1
            return connection_id

    def _claim_account(
        self,
        account_id: int,
        connection_id: int,
    ) -> bool:
        """占用的账号一次性只能被一条连接使用。"""
        with self.account_lock:
            if account_id in self.active_accounts:
                return False

            self.active_accounts[account_id] = connection_id
            self.connection_accounts[connection_id] = account_id
            return True

    def _release_connection_account(
        self,
        connection_id: int,
    ) -> None:
        with self.account_lock:
            account_id = self.connection_accounts.pop(
                connection_id,
                None,
            )

            if account_id is None:
                return

            if self.active_accounts.get(account_id) == connection_id:
                del self.active_accounts[account_id]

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
        start_rag_prewarm()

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
            try:
                self._close_all_sessions()
            finally:
                stop_rag()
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
        account = None
        # bytearray 线性追加，避免大请求（多模态图片 Base64）反复拼接 bytes。
        buffer = bytearray()
        connection_id = self._allocate_connection_id()

        try:
            while True:
                data = conn.recv(RECV_SIZE)

                if not data:
                    break

                buffer.extend(data)

                while True:
                    newline = buffer.find(b"\n")

                    if newline < 0:
                        break

                    line = bytes(buffer[:newline])
                    del buffer[:newline + 1]

                    if not line.strip():
                        continue

                    request = _parse_request(line)

                    if request is None:
                        continue

                    request_type = request.get("type")

                    if request_type == "send_code":
                        self._handle_send_code(
                            conn,
                            request,
                            account,
                            session,
                        )

                    elif request_type == "send_reset_code":
                        self._handle_send_reset_code(
                            conn,
                            request,
                            account,
                            session,
                        )

                    elif request_type == "reset_password":
                        self._handle_reset_password(
                            conn,
                            request,
                            account,
                            session,
                        )

                    elif request_type == "register":
                        account = self._handle_register(
                            conn,
                            request,
                            account,
                            session,
                            connection_id,
                        )

                    elif request_type == "login":
                        account = self._handle_login(
                            conn,
                            request,
                            account,
                            session,
                            connection_id,
                        )

                    elif request_type == "logout":
                        self._handle_logout(
                            conn,
                            session,
                            connection_id,
                        )
                        session = None
                        account = None

                    elif request_type == "update_profile":
                        account = self._handle_update_profile(
                            conn,
                            request,
                            account,
                        )

                    elif request_type == "change_password":
                        self._handle_change_password(
                            conn,
                            request,
                            account,
                        )

                    elif request_type == "connect":
                        session = self._handle_connect(
                            conn,
                            addr,
                            request,
                            session,
                            account,
                        )

                    elif request_type == "chat":
                        self._handle_chat(conn, request, session)

                    elif request_type == "multimodal_hybrid":
                        self._handle_multimodal_hybrid(
                            conn,
                            request,
                            session,
                        )

                    elif request_type == "tool_call_result":
                        self._handle_tool_call_result(
                            conn,
                            request,
                            session,
                        )

                    elif request_type == "tool_confirm_result":
                        self._handle_tool_confirm_result(
                            conn,
                            request,
                            session,
                        )

                    elif request_type == "file_upload_begin":
                        self._handle_file_receive_begin(
                            conn,
                            request,
                            session,
                        )

                    elif request_type == "file_upload_chunk":
                        self._handle_file_receive_chunk(
                            conn,
                            request,
                            session,
                        )

                    elif request_type == "file_upload_end":
                        self._handle_file_receive_end(
                            conn,
                            request,
                            session,
                        )

                    elif request_type == "file_upload_cancel":
                        self._handle_file_receive_cancel(
                            conn,
                            request,
                            session,
                        )

                    elif request_type == "history_list":
                        self._handle_history_list(
                            conn,
                            request,
                            session,
                            account,
                        )

                    elif request_type == "history_load":
                        self._handle_history_load(
                            conn,
                            request,
                            session,
                            account,
                        )

                    elif request_type == "history_new":
                        self._handle_history_new(
                            conn,
                            request,
                            session,
                            account,
                        )

                    elif request_type == "history_save":
                        self._handle_history_save(
                            conn,
                            request,
                            session,
                            account,
                        )

                    elif request_type == "history_delete":
                        self._handle_history_delete(
                            conn,
                            request,
                            session,
                            account,
                        )

                    elif request_type == "history_export":
                        self._handle_history_export(
                            conn,
                            request,
                            session,
                            account,
                        )

                    elif request_type.startswith("work_order_"):
                        try:
                            # 客户端工单请求由协议层解析，创建、权限检查和状态变更交给工单服务。
                            # 在工单请求的异常处理范围内加载工单服务，避免其依赖异常影响其他请求。
                            from monitor_class.work_order.work_order_protocol import (
                                handle_work_order_request,
                            )

                            handle_work_order_request(
                                request,
                                account=account,
                                send=lambda event: _send_event(conn, event),
                            )
                        except Exception:
                            logger.exception("处理工单请求失败")
                            _send_event(
                                conn,
                                {
                                    "type": "work_order_error",
                                    "request_type": request_type,
                                    "success": False,
                                    "message": "处理工单请求失败",
                                },
                            )

                    elif request_type.startswith("mailbox_"):
                        try:
                            # 按请求加载信箱协议，加载失败时仍由本分支向客户端返回错误。
                            from monitor_class.mailbox.mailbox_protocol import (
                                handle_mailbox_request,
                            )

                            handle_mailbox_request(
                                request,
                                account=account,
                                send=lambda event: _send_event(conn, event),
                            )
                        except Exception:
                            logger.exception("处理钉钉信箱请求失败")
                            _send_event(
                                conn,
                                {
                                    "type": "mailbox_error",
                                    "request_type": request_type,
                                    "success": False,
                                    "message": "处理钉钉信箱请求失败",
                                },
                            )

                    elif request_type.startswith("dingtalk_auth_"):
                        try:
                            # 将钉钉认证模块的导入异常限制在认证请求内，普通登录不受影响。
                            from ding_talk_class.dingtalk_oauth import (
                                handle_dingtalk_auth_request,
                            )

                            handle_dingtalk_auth_request(
                                request,
                                account=account,
                                send=lambda event: _send_event(conn, event),
                            )

                            # 先 connect 后绑定钉钉时，绑定完成后补登记当前会话，
                            # 否则实时审批通知需要等到重连或调用监控工具才会登记。
                            if (
                                session is not None
                                and request_type
                                in (
                                    "dingtalk_auth_status",
                                    "dingtalk_auth_current",
                                )
                            ):
                                try:
                                    # 审批监听依赖钉钉 Stream SDK，缺少该依赖时仍允许登录。
                                    from ding_talk_class.ding_talk_approval_monitor import (
                                        restore_approval_monitor,
                                    )

                                    restore_approval_monitor(session)
                                except Exception:
                                    logger.exception(
                                        "钉钉登录后恢复审批通知登记失败"
                                    )
                        except Exception:
                            logger.exception("处理钉钉登录请求失败")
                            _send_event(
                                conn,
                                {
                                    "type": "dingtalk_auth_error",
                                    "request_type": request_type,
                                    "success": False,
                                    "message": "处理钉钉登录请求失败",
                                },
                            )

                    elif request_type == "disconnect":
                        self._handle_disconnect(conn, session)
                        session = None

                    else:
                        _send_event(
                            conn,
                            {
                                "type": "error",
                                "message": "未知请求类型",
                            },
                        )

        except OSError:
            pass

        except Exception:
            logger.exception("处理客户端连接时发生异常")

        finally:
            try:
                if session is not None:
                    user_id = session.user_id
                    session.save_current_conversation()
                    session.close()
                    self._release_id(user_id)
                    logger.info(
                        f"user_id={user_id} 连接断开，ID 已回收"
                    )
            finally:
                self._release_connection_account(connection_id)

                try:
                    conn.close()
                except OSError:
                    pass

    # --------------------------------------------------------
    # 账号相关请求
    # --------------------------------------------------------

    def _auth_unavailable(self, conn: socket.socket) -> bool:
        if self.auth is None:
            _send_event(
                conn,
                {
                    "type": "auth_error",
                    "message": "账号服务未初始化",
                },
            )
            return True

        return False

    def _handle_send_code(
        self,
        conn: socket.socket,
        request: dict,
        account: dict | None,
        session: UserSession | None,
    ) -> None:
        if self._auth_unavailable(conn):
            return

        if account is not None or session is not None:
            _send_event(
                conn,
                {
                    "type": "auth_error",
                    "message": "当前连接已登录，无法重复注册",
                },
            )
            return

        email = str(request.get("email") or "").strip().lower()

        try:
            expires_in = self.auth.send_register_code(email)
        except AuthError as exc:
            _send_event(
                conn,
                {
                    "type": "auth_error",
                    "message": str(exc),
                },
            )
            return
        except Exception:
            logger.exception("发送注册验证码失败")
            _send_event(
                conn,
                {
                    "type": "auth_error",
                    "message": "发送验证码失败，请稍后重试",
                },
            )
            return

        _send_event(
            conn,
            {
                "type": "code_sent",
                "email": email,
                "expires_in": expires_in,
            },
        )

    def _handle_send_reset_code(
        self,
        conn: socket.socket,
        request: dict,
        account: dict | None,
        session: UserSession | None,
    ) -> None:
        """发送重置密码验证码（仅未登录状态可用）。"""
        if self._auth_unavailable(conn):
            return

        if account is not None or session is not None:
            _send_event(
                conn,
                {
                    "type": "reset_error",
                    "message": "当前连接已登录，无法重置密码",
                },
            )
            return

        email = str(request.get("email") or "").strip().lower()

        try:
            expires_in = self.auth.send_reset_code(email)
        except AuthError as exc:
            _send_event(
                conn,
                {
                    "type": "reset_error",
                    "message": str(exc),
                },
            )
            return
        except Exception:
            logger.exception("发送重置密码验证码失败")
            _send_event(
                conn,
                {
                    "type": "reset_error",
                    "message": "发送验证码失败，请稍后重试",
                },
            )
            return

        _send_event(
            conn,
            {
                "type": "reset_code_sent",
                "email": email,
                "expires_in": expires_in,
            },
        )

    def _handle_reset_password(
        self,
        conn: socket.socket,
        request: dict,
        account: dict | None,
        session: UserSession | None,
    ) -> None:
        """校验邮箱验证码并重置密码（仅未登录状态可用）。"""
        if self._auth_unavailable(conn):
            return

        if account is not None or session is not None:
            _send_event(
                conn,
                {
                    "type": "reset_error",
                    "message": "当前连接已登录，无法重置密码",
                },
            )
            return

        email = str(request.get("email") or "").strip().lower()

        try:
            self.auth.reset_password(
                email=email,
                code=request.get("code", ""),
                new_password=request.get("new_password", ""),
            )
        except AuthError as exc:
            _send_event(
                conn,
                {
                    "type": "reset_error",
                    "message": str(exc),
                },
            )
            return
        except Exception:
            logger.exception("重置密码失败")
            _send_event(
                conn,
                {
                    "type": "reset_error",
                    "message": "重置密码失败，请稍后重试",
                },
            )
            return

        _send_event(
            conn,
            {
                "type": "password_reset",
                "email": email,
                "message": "密码已重置，请使用新密码登录",
            },
        )

    def _handle_register(
        self,
        conn: socket.socket,
        request: dict,
        account: dict | None,
        session: UserSession | None,
        connection_id: int,
    ) -> dict | None:
        if self._auth_unavailable(conn):
            return account

        if account is not None or session is not None:
            _send_event(
                conn,
                {
                    "type": "auth_error",
                    "message": "当前连接已登录，无法重复注册",
                },
            )
            return account

        try:
            new_account = self.auth.register(
                email=request.get("email", ""),
                username=request.get("username", ""),
                password=request.get("password", ""),
                code=request.get("code", ""),
            )
        except AuthError as exc:
            _send_event(
                conn,
                {
                    "type": "auth_error",
                    "message": str(exc),
                },
            )
            return None
        except Exception:
            logger.exception("注册账号失败")
            _send_event(
                conn,
                {
                    "type": "auth_error",
                    "message": "注册失败，请稍后重试",
                },
            )
            return None

        if not self._claim_account(
            new_account["account_id"],
            connection_id,
        ):
            _send_event(
                conn,
                {
                    "type": "auth_error",
                    "code": "account_in_use",
                    "message": "该账号已在其他窗口登录",
                },
            )
            return None

        _send_event(
            conn,
            {
                "type": "registered",
                "account_id": new_account["account_id"],
                "email": new_account["email"],
                "username": new_account["username"],
                "dingtalk_user_id": new_account.get(
                    "dingtalk_user_id",
                    "",
                ),
                "dingtalk_dept_id": int(
                    new_account.get("dingtalk_dept_id") or 0
                ),
            },
        )

        return new_account

    def _handle_login(
        self,
        conn: socket.socket,
        request: dict,
        account: dict | None,
        session: UserSession | None,
        connection_id: int,
    ) -> dict | None:
        if self._auth_unavailable(conn):
            return account

        if account is not None or session is not None:
            _send_event(
                conn,
                {
                    "type": "auth_error",
                    "message": "当前连接已登录",
                },
            )
            return account

        try:
            new_account = self.auth.login(
                login=request.get("account", ""),
                password=request.get("password", ""),
            )
        except AuthError as exc:
            _send_event(
                conn,
                {
                    "type": "auth_error",
                    "message": str(exc),
                },
            )
            return None
        except Exception:
            logger.exception("账号登录失败")
            _send_event(
                conn,
                {
                    "type": "auth_error",
                    "message": "登录失败，请稍后重试",
                },
            )
            return None

        if not self._claim_account(
            new_account["account_id"],
            connection_id,
        ):
            _send_event(
                conn,
                {
                    "type": "auth_error",
                    "code": "account_in_use",
                    "message": "该账号已在其他窗口登录",
                },
            )
            return None

        _send_event(
            conn,
            {
                "type": "logged_in",
                "account_id": new_account["account_id"],
                "email": new_account["email"],
                "username": new_account["username"],
                "dingtalk_user_id": new_account.get(
                    "dingtalk_user_id",
                    "",
                ),
                "dingtalk_dept_id": int(
                    new_account.get("dingtalk_dept_id") or 0
                ),
            },
        )

        return new_account

    def _handle_logout(
        self,
        conn: socket.socket,
        session: UserSession | None,
        connection_id: int,
    ) -> None:
        """退出登录：结束模型会话并释放账号占用。"""
        if session is not None:
            user_id = session.user_id
            session.save_current_conversation()
            session.close()
            self._release_id(user_id)

        self._release_connection_account(connection_id)

        _send_event(
            conn,
            {
                "type": "logged_out",
            },
        )

    def _handle_update_profile(
        self,
        conn: socket.socket,
        request: dict,
        account: dict | None,
    ) -> dict | None:
        if self._auth_unavailable(conn):
            return account

        if account is None:
            _send_event(
                conn,
                {
                    "type": "profile_error",
                    "message": "请先登录账号",
                },
            )
            return account

        try:
            updated = self.auth.change_username(
                account["account_id"],
                request.get("username", ""),
            )
        except AuthError as exc:
            _send_event(
                conn,
                {
                    "type": "profile_error",
                    "message": str(exc),
                },
            )
            return account
        except Exception:
            logger.exception("更新个人信息失败")
            _send_event(
                conn,
                {
                    "type": "profile_error",
                    "message": "更新失败，请稍后重试",
                },
            )
            return account

        _send_event(
            conn,
            {
                "type": "profile_updated",
                "account_id": updated["account_id"],
                "email": updated["email"],
                "username": updated["username"],
            },
        )

        return updated

    def _handle_change_password(
        self,
        conn: socket.socket,
        request: dict,
        account: dict | None,
    ) -> None:
        if self._auth_unavailable(conn):
            return

        if account is None:
            _send_event(
                conn,
                {
                    "type": "profile_error",
                    "message": "请先登录账号",
                },
            )
            return

        try:
            self.auth.change_password(
                account["account_id"],
                request.get("old_password", ""),
                request.get("new_password", ""),
            )
        except AuthError as exc:
            _send_event(
                conn,
                {
                    "type": "profile_error",
                    "message": str(exc),
                },
            )
            return
        except Exception:
            logger.exception("修改密码失败")
            _send_event(
                conn,
                {
                    "type": "profile_error",
                    "message": "修改密码失败，请稍后重试",
                },
            )
            return

        _send_event(
            conn,
            {
                "type": "password_changed",
            },
        )

    def _apply_connect_dingtalk_identity(
        self,
        conn: socket.socket,
        request: dict,
        account: dict,
    ) -> dict | None:
        """把 connect 请求里的钉钉身份保存到账号。

        请求中未出现的字段保持账号原值；出现的字段按新值保存，
        空字符串 / 0 表示清除。保存失败返回 None。
        """
        has_user_id = "dingtalk_user_id" in request
        has_dept_id = "dingtalk_dept_id" in request

        if not has_user_id and not has_dept_id:
            return account

        if has_user_id:
            new_user_id = str(
                request.get("dingtalk_user_id") or ""
            ).strip()
        else:
            new_user_id = str(
                account.get("dingtalk_user_id") or ""
            )

        if has_dept_id:
            try:
                new_dept_id = int(
                    request.get("dingtalk_dept_id") or 0
                )
            except (TypeError, ValueError):
                _send_event(
                    conn,
                    {
                        "type": "connect_failed",
                        "message": "部门 ID 必须是非负整数",
                    },
                )
                return None

            if new_dept_id < 0:
                _send_event(
                    conn,
                    {
                        "type": "connect_failed",
                        "message": "部门 ID 必须是非负整数",
                    },
                )
                return None
        else:
            new_dept_id = int(
                account.get("dingtalk_dept_id") or 0
            )

        if self.auth is not None:
            try:
                self.auth.update_dingtalk_identity(
                    account["account_id"],
                    new_user_id,
                    new_dept_id,
                )
            except Exception:
                logger.exception("保存钉钉身份失败")
                _send_event(
                    conn,
                    {
                        "type": "connect_failed",
                        "message": "保存钉钉身份失败，请稍后重试",
                    },
                )
                return None

        account["dingtalk_user_id"] = new_user_id
        account["dingtalk_dept_id"] = new_dept_id

        return account

    def _make_dingtalk_identity_saver(self, account: dict):
        """构造会话内修改钉钉身份时的持久化回调。"""
        def saver(
            account_id: int,
            user_id: str,
            dept_id: int,
        ) -> None:
            if self.auth is not None:
                self.auth.update_dingtalk_identity(
                    account_id,
                    user_id,
                    dept_id,
                )

            account["dingtalk_user_id"] = user_id
            account["dingtalk_dept_id"] = dept_id

        return saver

    def _handle_connect(
        self,
        conn: socket.socket,
        addr: tuple,
        request: dict,
        session: UserSession | None,
        account: dict | None,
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

        if account is None:
            _send_event(
                conn,
                {
                    "type": "connect_failed",
                    "message": "请先登录账号",
                },
            )
            return None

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

        # 钉钉身份只能通过 OAuth 登录绑定（dingtalk_oauth.db）获得；
        # connect 请求里的手动钉钉 userId / 部门 ID 不再写入账号。

        user_id = None

        try:
            user_id = self._allocate_id()
            new_session = UserSession(
                user_id,
                sk_key.strip(),
                self._make_sender(conn, user_id),
                model,
                account,
                dingtalk_identity_saver=(
                    self._make_dingtalk_identity_saver(account)
                ),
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

        # 客户端可在未连接模型时浏览历史，并指定连接后继续的会话。
        initial_conversation_id = request.get("conversation_id")

        if isinstance(initial_conversation_id, str):
            initial_conversation_id = initial_conversation_id.strip()
        else:
            initial_conversation_id = ""

        if initial_conversation_id:
            try:
                new_session.load_conversation(
                    initial_conversation_id
                )
            except Exception:
                logger.exception(
                    f"user_id={user_id} 连接时加载会话失败，"
                    f"将使用新会话：{initial_conversation_id}"
                )

        with self.lock:
            self.sessions[user_id] = new_session

        logger.info(
            f"user_id={user_id} "
            f"account_id={account.get('account_id')} "
            f"model={model} 已连接，addr={addr}"
        )

        _send_event(
            conn,
            {
                "type": "connected",
                "user_id": user_id,
                "account_id": account.get("account_id"),
                "email": account.get("email", ""),
                "username": account.get("username", ""),
                "model": model,
                "conversation_id": new_session.conversation_id,
                "title": new_session.conversation_title,
                "dingtalk_user_id": new_session.dingtalk_user_id,
                "dingtalk_dept_id": new_session.dingtalk_dept_id,
            },
        )

        try:
            # 在恢复监听时加载钉钉 SDK，失败时保留已经建立的会话。
            from ding_talk_class.ding_talk_approval_monitor import restore_approval_monitor
            restore_approval_monitor(new_session)
        except Exception:
            logger.exception("恢复钉钉审批监听失败")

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
        if not self._check_identity(conn, request, session):
            return

        text = request.get("text")

        if not isinstance(text, str) or not text.strip():
            session.send({
                "type": "error",
                "message": "text 为空",
            })
            return

        if not session.try_begin_infer():
            session.send({
                "type": "error",
                "message": "当前正在生成，请稍后再试",
            })
            return

        threading.Thread(
            target=session.run_chat,
            args=(text.strip(),),
            daemon=True,
        ).start()

    def _handle_multimodal_hybrid(
        self,
        conn: socket.socket,
        request: dict,
        session: UserSession | None,
    ) -> None:
        """多模态图片请求（联调版）：只校验、记录并回执，暂不进入模型。"""
        if not self._check_identity(conn, request, session):
            return

        text = request.get("text")

        if not isinstance(text, str):
            text = ""

        text = text.strip()

        images = request.get("images")

        if not isinstance(images, list) or not images:
            session.send({
                "type": "error",
                "message": "multimodal_hybrid 缺少 images",
            })
            return

        if len(images) > MULTIMODAL_MAX_IMAGES:
            session.send({
                "type": "error",
                "message": (
                    f"最多支持 {MULTIMODAL_MAX_IMAGES} 张图片"
                ),
            })
            return

        summaries: list[dict] = []
        forward_images: list[dict] = []
        total_bytes = 0

        for index, item in enumerate(images, start=1):
            if not isinstance(item, dict):
                session.send({
                    "type": "error",
                    "message": f"第 {index} 张图片格式不正确",
                })
                return

            data = item.get("data")

            if not isinstance(data, str) or not data:
                session.send({
                    "type": "error",
                    "message": f"第 {index} 张图片缺少 data",
                })
                return

            try:
                raw = base64.b64decode(data, validate=True)
            except Exception:
                session.send({
                    "type": "error",
                    "message": f"第 {index} 张图片 Base64 解码失败",
                })
                return

            size = len(raw)

            if size > MULTIMODAL_MAX_IMAGE_BYTES:
                limit_mb = MULTIMODAL_MAX_IMAGE_BYTES // (
                    1024 * 1024
                )
                session.send({
                    "type": "error",
                    "message": (
                        f"第 {index} 张图片超过 {limit_mb}MB"
                    ),
                })
                return

            total_bytes += size

            summaries.append({
                "index": index,
                "name": str(item.get("name") or ""),
                "mime": str(item.get("mime") or ""),
                "declared_size": item.get("size", 0),
                "decoded_bytes": size,
                "data_length": len(data),
                "data_prefix": data[:32],
            })

            forward_images.append({
                "name": str(item.get("name") or ""),
                "mime": (
                    str(item.get("mime") or "image/jpeg")
                    or "image/jpeg"
                ),
                "data": data,
                "raw_bytes": size,
            })

        if total_bytes > MULTIMODAL_MAX_TOTAL_BYTES:
            session.send({
                "type": "error",
                "message": "图片总大小超限",
            })
            return

        logger.info(
            f"user_id={session.user_id} multimodal_hybrid "
            f"text_len={len(text)} "
            f"image_count={len(summaries)} "
            f"total_bytes={total_bytes}"
        )

        for summary in summaries:
            logger.info(
                f"user_id={session.user_id} 图片：{summary}"
            )

        if MULTIMODAL_INFER_ENABLED:
            if not session.try_begin_infer():
                session.send({
                    "type": "error",
                    "message": "当前正在生成，请稍后再试",
                })
                return

            threading.Thread(
                target=session.run_multimodal_hybrid,
                args=(text, forward_images),
                daemon=True,
            ).start()
            return

        session.send({
            "type": "multimodal_hybrid_received",
            "text_length": len(text),
            "image_count": len(summaries),
            "total_bytes": total_bytes,
            "images": summaries,
        })



    def _handle_tool_call_result(
        self,
        conn: socket.socket,
        request: dict,
        session: UserSession | None,
    ) -> None:
        if not self._check_identity(conn, request, session):
            return

        call_id = request.get("call_id")

        if not isinstance(call_id, str) or not call_id.strip():
            session.send({
                "type": "error",
                "message": "tool_call_result 缺少 call_id",
            })
            return

        payload = {
            "ok": bool(request.get("ok")),
            "exit_code": request.get("exit_code"),
            "timed_out": bool(request.get("timed_out")),
            "duration_ms": request.get("duration_ms"),
            "cwd": str(request.get("cwd") or ""),
            "stdout": str(request.get("stdout") or ""),
            "stderr": str(request.get("stderr") or ""),
        }

        found = session.resolve_client_tool_result(
            call_id.strip(),
            payload,
        )

        if not found:
            logger.warning(
                f"user_id={session.user_id} "
                f"未匹配的 tool_call_result: {call_id}"
            )

    def _handle_tool_confirm_result(
        self,
        conn: socket.socket,
        request: dict,
        session: UserSession | None,
    ) -> None:
        """处理客户端对引擎侧工具确认弹窗的回应。"""
        if not self._check_identity(conn, request, session):
            return

        call_id = request.get("call_id")

        if not isinstance(call_id, str) or not call_id.strip():
            session.send({
                "type": "error",
                "message": "tool_confirm_result 缺少 call_id",
            })
            return

        confirmed = request.get("confirmed") is True

        found = session.resolve_client_confirmation(
            call_id.strip(),
            confirmed,
        )

        if not found:
            logger.warning(
                f"user_id={session.user_id} "
                f"未匹配的 tool_confirm_result: {call_id}"
            )
            return

        logger.info(
            f"user_id={session.user_id} "
            f"工具确认 call_id={call_id} "
            f"confirmed={confirmed}"
        )

    # --------------------------------------------------------
    # 文件接收（客户端上传）
    # --------------------------------------------------------

    def _handle_file_receive_begin(
        self,
        conn: socket.socket,
        request: dict,
        session: UserSession | None,
    ) -> None:
        if not self._check_identity(conn, request, session):
            return

        upload_id = str(
            request.get("upload_id") or ""
        ).strip()

        try:
            payload = session.receive_manager.begin(
                upload_id=upload_id,
                file_name=str(
                    request.get("file_name") or ""
                ),
                file_size=request.get("file_size"),
                mime=str(request.get("mime") or ""),
                conversation_id=str(
                    request.get("conversation_id") or ""
                ),
            )
        except FileReceiveError as exc:
            session.send({
                "type": "file_upload_error",
                "upload_id": upload_id,
                "message": str(exc),
            })
            return
        except Exception:
            logger.exception(
                f"user_id={session.user_id} "
                f"文件接收开始失败 upload_id={upload_id}"
            )
            session.receive_manager.abort("接收处理异常")
            session.send({
                "type": "file_upload_error",
                "upload_id": upload_id,
                "message": "文件上传失败，请稍后重试",
            })
            return

        session.send({
            "type": "file_upload_ready",
            **payload,
        })

    def _handle_file_receive_chunk(
        self,
        conn: socket.socket,
        request: dict,
        session: UserSession | None,
    ) -> None:
        if not self._check_identity(conn, request, session):
            return

        upload_id = str(
            request.get("upload_id") or ""
        ).strip()

        try:
            payload = session.receive_manager.write_chunk(
                upload_id=upload_id,
                index=request.get("index"),
                data_b64=request.get("data"),
            )
        except FileReceiveError as exc:
            session.send({
                "type": "file_upload_error",
                "upload_id": upload_id,
                "message": str(exc),
            })
            return
        except Exception:
            logger.exception(
                f"user_id={session.user_id} "
                f"文件接收分片失败 upload_id={upload_id}"
            )
            session.receive_manager.abort("接收处理异常")
            session.send({
                "type": "file_upload_error",
                "upload_id": upload_id,
                "message": "文件上传失败，请稍后重试",
            })
            return

        session.send({
            "type": "file_upload_progress",
            **payload,
        })

    def _handle_file_receive_end(
        self,
        conn: socket.socket,
        request: dict,
        session: UserSession | None,
    ) -> None:
        if not self._check_identity(conn, request, session):
            return

        upload_id = str(
            request.get("upload_id") or ""
        ).strip()

        try:
            payload = session.receive_manager.finish(
                upload_id=upload_id,
                sha256=str(request.get("sha256") or ""),
            )
        except FileReceiveError as exc:
            session.send({
                "type": "file_upload_error",
                "upload_id": upload_id,
                "message": str(exc),
            })
            return
        except Exception:
            logger.exception(
                f"user_id={session.user_id} "
                f"文件接收结束失败 upload_id={upload_id}"
            )
            session.receive_manager.abort("接收处理异常")
            session.send({
                "type": "file_upload_error",
                "upload_id": upload_id,
                "message": "文件保存失败，请稍后重试",
            })
            return

        session.send({
            "type": "file_upload_done",
            **payload,
        })

    def _handle_file_receive_cancel(
        self,
        conn: socket.socket,
        request: dict,
        session: UserSession | None,
    ) -> None:
        if not self._check_identity(conn, request, session):
            return

        upload_id = str(
            request.get("upload_id") or ""
        ).strip()

        try:
            payload = session.receive_manager.cancel(
                upload_id=upload_id,
            )
        except FileReceiveError as exc:
            session.send({
                "type": "file_upload_error",
                "upload_id": upload_id,
                "message": str(exc),
            })
            return
        except Exception:
            logger.exception(
                f"user_id={session.user_id} "
                f"取消文件接收失败 upload_id={upload_id}"
            )
            session.receive_manager.abort("接收处理异常")
            session.send({
                "type": "file_upload_error",
                "upload_id": upload_id,
                "message": "取消上传失败，请稍后重试",
            })
            return

        session.send({
            "type": "file_upload_cancelled",
            **payload,
        })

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

    # --------------------------------------------------------
    # 账号级历史会话（不依赖 sk-key / 模型会话）
    # --------------------------------------------------------

    def _check_account(
        self,
        conn: socket.socket,
        account: dict | None,
    ) -> bool:
        """校验账号登录态；失败时发送 history_error。"""
        if account is None:
            _send_event(
                conn,
                {
                    "type": "history_error",
                    "message": "请先登录账号",
                },
            )
            return False

        return True

    def _history_store_for(
        self,
        account: dict,
    ) -> ConversationStore:
        """按账号返回历史会话存储。"""
        return ConversationStore(
            HISTORY_ROOT_DIR,
            account["history_key"],
        )

    @staticmethod
    def _history_sender(
        conn: socket.socket,
        session: UserSession | None,
    ):
        """有模型会话时走 session.send，否则直接写连接。"""
        if session is not None:
            return session.send

        def send(event: dict) -> bool:
            try:
                _send_event(conn, event)
                return True
            except Exception:
                return False

        return send

    def _handle_history_list(
        self,
        conn: socket.socket,
        request: dict,
        session: UserSession | None,
        account: dict | None,
    ) -> None:
        if not self._check_account(conn, account):
            return

        send = self._history_sender(conn, session)

        try:
            if session is not None:
                conversations = session.list_history()
            else:
                store = self._history_store_for(account)
                conversations = store.list_conversations()
        except Exception:
            logger.exception(
                "读取历史会话列表失败 "
                f"account_id={account.get('account_id')}"
            )
            send({
                "type": "history_error",
                "message": "读取历史会话列表失败",
            })
            return

        send({
            "type": "history_list_result",
            "conversations": conversations,
        })

    def _handle_history_load(
        self,
        conn: socket.socket,
        request: dict,
        session: UserSession | None,
        account: dict | None,
    ) -> None:
        if not self._check_account(conn, account):
            return

        send = self._history_sender(conn, session)

        conversation_id = request.get("conversation_id")

        if (
            not isinstance(conversation_id, str)
            or not conversation_id.strip()
        ):
            send({
                "type": "history_error",
                "message": "conversation_id 为空",
            })
            return

        conversation_id = conversation_id.strip()

        try:
            if session is not None:
                payload = session.load_conversation(
                    conversation_id
                )
            else:
                store = self._history_store_for(account)
                payload = store.load_conversation(
                    conversation_id
                )
        except Exception as exc:
            logger.exception(
                "加载会话失败 "
                f"account_id={account.get('account_id')} "
                f"conversation_id={conversation_id}"
            )
            send({
                "type": "history_error",
                "message": str(exc),
            })
            return

        logger.info(
            "已加载会话 "
            f"account_id={account.get('account_id')} "
            f"conversation_id={conversation_id}"
        )

        send({
            "type": "history_loaded",
            **payload,
        })

    def _handle_history_new(
        self,
        conn: socket.socket,
        request: dict,
        session: UserSession | None,
        account: dict | None,
    ) -> None:
        if not self._check_account(conn, account):
            return

        if session is None:
            _send_event(
                conn,
                {
                    "type": "history_error",
                    "message": "请先输入 sk-key 连接模型后再新建对话",
                },
            )
            return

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
        account: dict | None,
    ) -> None:
        if not self._check_account(conn, account):
            return

        if session is None:
            _send_event(
                conn,
                {
                    "type": "history_error",
                    "message": "请先输入 sk-key 连接模型后再保存对话",
                },
            )
            return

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

    def _handle_history_delete(
        self,
        conn: socket.socket,
        request: dict,
        session: UserSession | None,
        account: dict | None,
    ) -> None:
        if not self._check_account(conn, account):
            return

        send = self._history_sender(conn, session)

        conversation_id = request.get("conversation_id")

        if (
            not isinstance(conversation_id, str)
            or not conversation_id.strip()
        ):
            send({
                "type": "history_error",
                "message": "conversation_id 为空",
            })
            return

        conversation_id = conversation_id.strip()

        is_active = (
            session is not None
            and session.conversation_id == conversation_id
        )

        if is_active and session.infer_lock.locked():
            send({
                "type": "history_error",
                "message": "正在生成回答，暂不能删除当前对话",
            })
            return

        if (
            is_active
            and session is not None
            and session.receive_manager.has_active_upload
        ):
            send({
                "type": "history_error",
                "message": "正在上传文件，暂不能删除当前对话",
            })
            return

        store = self._history_store_for(account)

        try:
            store.delete_conversation(conversation_id)
        except FileNotFoundError:
            if not is_active:
                send({
                    "type": "history_error",
                    "message": "会话不存在或已被删除",
                })
                return

            logger.warning(
                "当前会话文件不存在，已重置会话："
                f"{conversation_id}"
            )
        except Exception as exc:
            logger.exception(
                "删除会话失败 "
                f"account_id={account.get('account_id')} "
                f"conversation_id={conversation_id}"
            )
            send({
                "type": "history_error",
                "message": str(exc),
            })
            return

        new_conversation = None

        if is_active:
            # 用户选择“直接删除并重置”：文件删除成功后，放弃
            # 内存中的当前会话，切到一个新的空会话，避免后续
            # 回答把旧文件重新写回来。
            try:
                new_conversation = (
                    session.reset_to_new_conversation()
                )
            except Exception:
                logger.exception(
                    "重置当前会话失败 "
                    f"user_id={session.user_id}"
                )
                send({
                    "type": "history_error",
                    "message": "对话文件已删除，但会话重置失败，请重试",
                })
                return

        event = {
            "type": "history_deleted",
            "conversation_id": conversation_id,
        }

        if new_conversation is not None:
            event["new_conversation"] = new_conversation

        send(event)

        logger.info(
            "已删除会话 "
            f"account_id={account.get('account_id')} "
            f"conversation_id={conversation_id} "
            f"active={is_active}"
        )

    def _handle_history_export(
        self,
        conn: socket.socket,
        request: dict,
        session: UserSession | None,
        account: dict | None,
    ) -> None:
        if not self._check_account(conn, account):
            return

        send = self._history_sender(conn, session)

        conversation_id = request.get("conversation_id")

        if (
            not isinstance(conversation_id, str)
            or not conversation_id.strip()
        ):
            send({
                "type": "history_error",
                "message": "conversation_id 为空",
            })
            return

        conversation_id = conversation_id.strip()

        try:
            store = self._history_store_for(account)
            data = store.load_conversation(conversation_id)
        except Exception as exc:
            logger.exception(
                "导出会话读取失败 "
                f"account_id={account.get('account_id')} "
                f"conversation_id={conversation_id}"
            )
            send({
                "type": "history_error",
                "message": str(exc),
            })
            return

        send({
            "type": "history_exported",
            "conversation": data,
        })

    def _handle_disconnect(
        self,
        conn: socket.socket,
        session: UserSession | None,
    ) -> None:
        """结束模型会话，但保留 TCP 连接与账号登录态。"""
        if session is None:
            _send_event(
                conn,
                {
                    "type": "error",
                    "message": "尚未建立连接",
                },
            )
            return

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
