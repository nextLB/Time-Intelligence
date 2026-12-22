"""钉钉 OAuth2 登录绑定。

App 通过现有 TCP 连接发起/轮询，钉钉回调由本机 9001 端口的 HTTP
服务接收；成功后写入已验证的钉钉身份并同步 accounts.dingtalk_user_id。
"""

from __future__ import annotations

import logging
import os
import secrets
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable
from urllib.parse import parse_qs, urlencode, urlparse

import httpx

from config import (
    ACCOUNT_DB_PATH,
    DATASETS_ROOT,
    DINGTALK_CLIENT_ID,
    DINGTALK_CLIENT_SECRET,
)


logger = logging.getLogger("agent_engine")

DEFAULT_REDIRECT_URI = "http://127.0.0.1:9001/oauth/dingtalk/callback"
AUTHORIZE_URL = "https://login.dingtalk.com/oauth2/auth"
USER_TOKEN_URL = "https://api.dingtalk.com/v1.0/oauth2/userAccessToken"
USER_INFO_URL = "https://api.dingtalk.com/v1.0/contact/users/me"
GET_BY_UNIONID_URL = "https://oapi.dingtalk.com/topapi/user/getbyunionid"

_STATE_TTL_SECONDS = 600
_states: dict[str, dict[str, Any]] = {}
_state_lock = threading.RLock()

_server: ThreadingHTTPServer | None = None
_server_thread: threading.Thread | None = None
_server_lock = threading.Lock()


def redirect_uri() -> str:
    return os.getenv(
        "DINGTALK_OAUTH_REDIRECT_URI", DEFAULT_REDIRECT_URI
    ).strip() or DEFAULT_REDIRECT_URI


def binding_db_path():
    return DATASETS_ROOT / "DingTalk" / "dingtalk_oauth.db"


def get_bound_identity(account_id: int) -> dict[str, Any] | None:
    """返回某个 App 账号通过 OAuth 验证并绑定的钉钉身份。"""
    path = binding_db_path()
    if not path.exists():
        return None
    try:
        conn = sqlite3.connect(
            "file:" + str(path) + "?mode=ro",
            uri=True,
            timeout=5,
        )
        conn.row_factory = sqlite3.Row
        try:
            row = conn.execute(
                """
                SELECT account_id, dingtalk_user_id, union_id, user_name
                FROM dingtalk_account_bindings
                WHERE account_id = ?
                """,
                (int(account_id),),
            ).fetchone()
        finally:
            conn.close()
        return dict(row) if row is not None else None
    except sqlite3.Error:
        logger.exception("读取钉钉登录绑定失败")
        return None


def list_bound_identities() -> dict[int, dict[str, Any]]:
    """返回所有通过 OAuth 验证过的 App账号 → 钉钉绑定。"""
    path = binding_db_path()
    if not path.exists():
        return {}
    try:
        conn = sqlite3.connect(
            "file:" + str(path) + "?mode=ro",
            uri=True,
            timeout=5,
        )
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute(
                """
                SELECT account_id, dingtalk_user_id, union_id, user_name
                FROM dingtalk_account_bindings
                """
            ).fetchall()
        finally:
            conn.close()
        return {int(row["account_id"]): dict(row) for row in rows}
    except sqlite3.Error:
        logger.exception("读取钉钉登录绑定列表失败")
        return {}


def is_dingtalk_bound(account_id: int) -> bool:
    return get_bound_identity(account_id) is not None


def _binding_conn() -> sqlite3.Connection:
    path = binding_db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS dingtalk_account_bindings (
            account_id INTEGER PRIMARY KEY,
            dingtalk_user_id TEXT NOT NULL UNIQUE,
            union_id TEXT NOT NULL DEFAULT '',
            user_name TEXT NOT NULL DEFAULT '',
            bound_at REAL NOT NULL,
            updated_at REAL NOT NULL
        )
        """
    )
    conn.commit()
    return conn


def _prune_states() -> None:
    now = time.time()
    for state, record in list(_states.items()):
        if float(record.get("expires_at") or 0) <= now:
            _states.pop(state, None)


def _result_payload(state: str, record: dict[str, Any]) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "type": "dingtalk_auth_status_result",
        "success": record.get("status") not in ("error", "expired"),
        "state": state,
        "status": record.get("status") or "pending",
        "accountId": record.get("account_id"),
        "message": record.get("message") or "",
    }
    if record.get("status") == "success":
        payload.update({
            "dingtalkUserId": record.get("dingtalk_user_id") or "",
            "unionId": record.get("union_id") or "",
            "name": record.get("name") or "",
        })
    return payload


def _get_account(account_id: int) -> dict[str, Any] | None:
    try:
        conn = sqlite3.connect(
            "file:" + str(ACCOUNT_DB_PATH) + "?mode=ro",
            uri=True,
            timeout=5,
        )
        conn.row_factory = sqlite3.Row
        try:
            row = conn.execute(
                "SELECT id, username, dingtalk_user_id FROM accounts WHERE id = ?",
                (int(account_id),),
            ).fetchone()
        finally:
            conn.close()
        return dict(row) if row is not None else None
    except sqlite3.Error:
        logger.exception("读取 OAuth 绑定账号失败")
        return None


def _save_binding(account_id: int, identity: dict[str, Any]) -> None:
    dingtalk_user_id = str(identity.get("dingtalk_user_id") or "").strip()
    if not dingtalk_user_id:
        raise RuntimeError("钉钉未返回有效的 userId")

    conn = _binding_conn()
    now = time.time()
    try:
        conflict = conn.execute(
            """
            SELECT account_id FROM dingtalk_account_bindings
            WHERE dingtalk_user_id = ? AND account_id <> ?
            """,
            (dingtalk_user_id, int(account_id)),
        ).fetchone()
        if conflict is not None:
            raise RuntimeError("该钉钉账号已绑定其他 App 账号")

        conn.execute(
            """
            INSERT INTO dingtalk_account_bindings (
                account_id, dingtalk_user_id, union_id, user_name,
                bound_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(account_id) DO UPDATE SET
                dingtalk_user_id = excluded.dingtalk_user_id,
                union_id = excluded.union_id,
                user_name = excluded.user_name,
                updated_at = excluded.updated_at
            """,
            (
                int(account_id),
                dingtalk_user_id,
                str(identity.get("union_id") or ""),
                str(identity.get("name") or ""),
                now,
                now,
            ),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    conn = sqlite3.connect(str(ACCOUNT_DB_PATH), timeout=10)
    try:
        conn.execute(
            "UPDATE accounts SET dingtalk_user_id = ? WHERE id = ?",
            (dingtalk_user_id, int(account_id)),
        )
        conn.commit()
    finally:
        conn.close()


async def _get_app_access_token() -> str:
    from ding_talk_class import ding_talk_mcp_tools

    return await ding_talk_mcp_tools.get_access_token()


def _exchange_code(code: str) -> dict[str, Any]:
    client_id = str(DINGTALK_CLIENT_ID or "").strip()
    client_secret = str(DINGTALK_CLIENT_SECRET or "").strip()
    if not client_id or not client_secret:
        raise RuntimeError("缺少 DINGTALK_CLIENT_ID / SECRET 配置")

    timeout = httpx.Timeout(30.0)
    with httpx.Client(timeout=timeout) as client:
        response = client.post(
            USER_TOKEN_URL,
            json={
                "clientId": client_id,
                "clientSecret": client_secret,
                "code": code,
                "grantType": "authorization_code",
            },
        )
        if response.status_code != 200:
            raise RuntimeError(
                f"钉钉用户 token 交换失败：HTTP {response.status_code} "
                f"{response.text[:300]}"
            )
        token_data = response.json()
        user_token = str(token_data.get("accessToken") or "").strip()
        if not user_token:
            raise RuntimeError(
                "钉钉用户 token 交换未返回 accessToken："
                + str(token_data)[:300]
            )

        response = client.get(
            USER_INFO_URL,
            headers={"x-acs-dingtalk-access-token": user_token},
        )
        if response.status_code != 200:
            raise RuntimeError(
                f"读取钉钉用户信息失败：HTTP {response.status_code} "
                f"{response.text[:300]}"
            )
        user_info = response.json()

    union_id = str(user_info.get("unionId") or user_info.get("unionid") or "").strip()
    name = str(user_info.get("nick") or "").strip()
    if not union_id:
        raise RuntimeError("钉钉用户信息未返回 unionId")

    from dingtalk_tools import _prepare_env, _run_async

    _prepare_env()
    app_token = _run_async(_get_app_access_token(), 30)
    with httpx.Client(timeout=timeout) as client:
        response = client.post(
            GET_BY_UNIONID_URL,
            params={"access_token": app_token},
            json={"unionid": union_id},
        )
    try:
        data = response.json()
    except Exception:
        data = {}
    result = data.get("result") if isinstance(data, dict) else None
    result = result if isinstance(result, dict) else {}
    dingtalk_user_id = str(
        result.get("userid")
        or result.get("userId")
        or data.get("userid")
        or ""
    ).strip()
    name = str(result.get("name") or name).strip()
    if response.status_code != 200 or data.get("errcode") not in (0, "0", None):
        raise RuntimeError(
            f"由 unionId 获取钉钉 userId 失败：{data.get('errmsg') or data}"
        )
    if not dingtalk_user_id:
        raise RuntimeError("未获取到钉钉 userId，请检查通讯录用户读取权限")

    return {
        "dingtalk_user_id": dingtalk_user_id,
        "union_id": union_id,
        "name": name,
        "corp_id": str(token_data.get("corpId") or ""),
    }


def _complete_login(state: str, code: str) -> tuple[bool, str]:
    now = time.time()
    with _state_lock:
        record = _states.get(state)
        if record is None:
            return False, "登录请求不存在或已过期"
        if float(record["expires_at"]) <= now:
            record["status"] = "expired"
            return False, "登录请求已过期，请重新发起"
        if record["status"] != "pending":
            return False, "该登录请求已处理或正在处理"
        record["status"] = "processing"
        account_id = int(record["account_id"])

    try:
        if not str(code or "").strip():
            raise RuntimeError("钉钉回调没有授权码")
        identity = _exchange_code(code)
        _save_binding(account_id, identity)
    except Exception as exc:
        with _state_lock:
            record = _states.get(state)
            if record is not None:
                record["status"] = "error"
                record["message"] = str(exc)
        logger.exception("完成钉钉 OAuth 登录失败")
        return False, str(exc)

    with _state_lock:
        record = _states.get(state)
        if record is not None:
            record["status"] = "success"
            record["dingtalk_user_id"] = identity["dingtalk_user_id"]
            record["union_id"] = identity["union_id"]
            record["name"] = identity.get("name") or ""

    logger.info(
        f"钉钉 OAuth 登录绑定成功 account_id={account_id} "
        f"dingtalk_user_id={identity['dingtalk_user_id']}"
    )
    return True, identity.get("name") or "钉钉账号"


class _OAuthCallbackHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        callback_path = urlparse(redirect_uri()).path or "/oauth/dingtalk/callback"
        if parsed.path != callback_path:
            self.send_error(404, "Not Found")
            return

        query = parse_qs(parsed.query)
        state = (query.get("state") or [""])[0].strip()
        code = (
            (query.get("authCode") or query.get("code") or [""])[0]
        ).strip()
        if not state:
            self._html(400, "授权失败：缺少 state")
            return

        success, message = _complete_login(state, code)
        if success:
            self._html(
                200,
                "钉钉登录绑定成功，请回到 HarnessApp 查看绑定状态。",
            )
        else:
            self._html(400, "钉钉登录绑定失败：" + message)

    def _html(self, status: int, text: str) -> None:
        from html import escape

        body = (
            "<!doctype html><html><head><meta charset=\"utf-8\">"
            "<title>HarnessApp 钉钉登录</title></head><body>"
            "<h2>" + escape(text) + "</h2></body></html>"
        ).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt: str, *args) -> None:
        # 不记录查询串：里面包含 authCode / state，不能写进日志。
        logger.info(
            "钉钉 OAuth 回调请求：%s %s",
            getattr(self, "command", ""),
            urlparse(getattr(self, "path", "")).path,
        )


def _ensure_callback_server() -> None:
    global _server, _server_thread
    if _server is not None:
        return
    with _server_lock:
        if _server is not None:
            return
        parsed = urlparse(redirect_uri())
        host = os.getenv("DINGTALK_OAUTH_LISTEN_HOST", "127.0.0.1").strip()
        port_text = os.getenv("DINGTALK_OAUTH_LISTEN_PORT", "").strip()
        port = int(port_text) if port_text else (parsed.port or 9001)
        server = ThreadingHTTPServer((host, port), _OAuthCallbackHandler)
        server.daemon_threads = True
        thread = threading.Thread(
            target=server.serve_forever,
            name="dingtalk-oauth-callback",
            daemon=True,
        )
        thread.start()
        _server = server
        _server_thread = thread
        logger.info(f"钉钉 OAuth 回调服务已启动：http://{host}:{port}{parsed.path}")


def start_dingtalk_login(account_id: int) -> dict[str, Any]:
    account = _get_account(account_id)
    if account is None:
        return {"success": False, "message": "App 账号不存在"}
    client_id = str(DINGTALK_CLIENT_ID or "").strip()
    if not client_id:
        return {"success": False, "message": "缺少 DINGTALK_CLIENT_ID 配置"}

    try:
        _ensure_callback_server()
    except Exception as exc:
        logger.exception("启动钉钉 OAuth 回调服务失败")
        return {
            "success": False,
            "message": f"无法启动 OAuth 回调服务（9001）：{exc}",
        }

    now = time.time()
    with _state_lock:
        _prune_states()
        state = secrets.token_urlsafe(24)
        _states[state] = {
            "account_id": int(account_id),
            "status": "pending",
            "created_at": now,
            "expires_at": now + _STATE_TTL_SECONDS,
            "message": "",
        }

    query = urlencode({
        "redirect_uri": redirect_uri(),
        "response_type": "code",
        "client_id": client_id,
        "scope": os.getenv("DINGTALK_OAUTH_SCOPE", "openid").strip() or "openid",
        "state": state,
        "prompt": "consent",
    })
    return {
        "success": True,
        "state": state,
        "authUrl": f"{AUTHORIZE_URL}?{query}",
        "expiresIn": _STATE_TTL_SECONDS,
        "redirectUri": redirect_uri(),
    }


def get_dingtalk_login_status(state: str) -> dict[str, Any]:
    with _state_lock:
        record = _states.get(str(state or ""))
        if record is None:
            return {
                "type": "dingtalk_auth_status_result",
                "success": False,
                "status": "unknown",
                "message": "登录请求不存在或已过期",
            }
        if (
            record.get("status") == "pending"
            and float(record.get("expires_at") or 0) <= time.time()
        ):
            record["status"] = "expired"
            record["message"] = "登录请求已过期，请重新发起"
        return _result_payload(str(state), dict(record))


def unbind_dingtalk(account_id: int) -> dict[str, Any]:
    conn = _binding_conn()
    try:
        conn.execute(
            "DELETE FROM dingtalk_account_bindings WHERE account_id = ?",
            (int(account_id),),
        )
        conn.commit()
    finally:
        conn.close()
    conn = sqlite3.connect(str(ACCOUNT_DB_PATH), timeout=10)
    try:
        conn.execute(
            "UPDATE accounts SET dingtalk_user_id = '' WHERE id = ?",
            (int(account_id),),
        )
        conn.commit()
    finally:
        conn.close()
    return {"success": True, "message": "已解除钉钉账号绑定"}


def handle_dingtalk_auth_request(
    request: dict[str, Any],
    *,
    account: dict[str, Any] | None,
    send: Callable[[dict], Any],
) -> None:
    request_type = str(request.get("type") or "")
    try:
        account_id = int((account or {}).get("account_id") or 0)
    except (TypeError, ValueError):
        account_id = 0
    if account_id <= 0:
        send({
            "type": "dingtalk_auth_error",
            "request_type": request_type,
            "success": False,
            "message": "请先登录 App 账号",
        })
        return

    if request_type == "dingtalk_auth_start":
        result = start_dingtalk_login(account_id)
        send({
            "type": "dingtalk_auth_started",
            "success": bool(result.get("success")),
            **{k: v for k, v in result.items() if k != "success"},
        })
    elif request_type == "dingtalk_auth_status":
        send(get_dingtalk_login_status(str(request.get("state") or "")))
    elif request_type == "dingtalk_auth_current":
        binding = get_bound_identity(account_id)
        send({
            "type": "dingtalk_auth_current_result",
            "success": True,
            "bound": binding is not None,
            "dingtalkUserId": (
                str(binding.get("dingtalk_user_id") or "")
                if binding else ""
            ),
            "name": (
                str(binding.get("user_name") or "")
                if binding else ""
            ),
        })
    elif request_type == "dingtalk_auth_unbind":
        result = unbind_dingtalk(account_id)
        send({
            "type": "dingtalk_auth_unbound",
            "success": bool(result.get("success")),
            "message": result.get("message") or "",
        })
    else:
        send({
            "type": "dingtalk_auth_error",
            "request_type": request_type,
            "success": False,
            "message": "不支持的钉钉登录请求",
        })
