"""账号注册、登录与邮箱验证码业务逻辑。"""

import hmac
import logging
import re
import secrets
import sqlite3
import time

from account_store import (
    AccountStore,
    hash_code,
    hash_password,
    make_history_key,
    verify_password,
)
from email_sender import EmailSendError, EmailSender


logger = logging.getLogger("agent_engine")


_EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

_CODE_PURPOSE_REGISTER = "register"
_CODE_PURPOSE_RESET_PASSWORD = "reset_password"


class AuthError(Exception):
    """账号相关业务错误，message 可直接返回给客户端。"""


class AuthService:
    """账号注册、登录和验证码发送。"""

    def __init__(
        self,
        store: AccountStore,
        sender: EmailSender,
        code_ttl_seconds: int,
        code_resend_seconds: int,
        code_hourly_limit: int,
        code_max_attempts: int,
        code_pepper: str,
    ):
        self.store = store
        self.sender = sender
        self.code_ttl_seconds = int(code_ttl_seconds)
        self.code_resend_seconds = int(code_resend_seconds)
        self.code_hourly_limit = int(code_hourly_limit)
        self.code_max_attempts = int(code_max_attempts)
        self.code_pepper = code_pepper

    # --------------------------------------------------------
    # 注册验证码
    # --------------------------------------------------------

    def send_register_code(self, email: str) -> int:
        """发送注册验证码，返回有效期秒数。"""
        email = self._normalize_email(email)

        if not self._is_valid_email(email):
            raise AuthError("邮箱格式不正确")

        if not self.sender.configured:
            raise AuthError("邮件服务未配置，请检查 .env")

        if self.store.find_account_by_email(email):
            raise AuthError("该邮箱已注册")

        now = int(time.time())
        self._ensure_can_send_code(
            email,
            _CODE_PURPOSE_REGISTER,
            now,
        )

        code = f"{secrets.randbelow(1_000_000):06d}"
        code_hash = hash_code(code, self.code_pepper)

        self.store.invalidate_codes(
            email,
            _CODE_PURPOSE_REGISTER,
            now,
        )

        code_id = self.store.create_code(
            email=email,
            purpose=_CODE_PURPOSE_REGISTER,
            code_hash=code_hash,
            expires_at=now + self.code_ttl_seconds,
            created_at=now,
        )

        try:
            self.sender.send_code(
                to_email=email,
                code=code,
                ttl_seconds=self.code_ttl_seconds,
            )
        except EmailSendError as exc:
            self.store.consume_code(code_id, now)
            raise AuthError(str(exc)) from exc

        logger.info("注册验证码已生成并发送")

        return self.code_ttl_seconds

    # --------------------------------------------------------
    # 忘记密码 / 重置密码
    # --------------------------------------------------------

    def _ensure_can_send_code(
        self,
        email: str,
        purpose: str,
        now: int,
    ) -> None:
        """检查验证码重发冷却与每小时发送上限。"""
        last_created_at = self.store.get_last_code_created_at(
            email,
            purpose,
        )

        if last_created_at is not None:
            elapsed = now - last_created_at

            if elapsed < self.code_resend_seconds:
                wait_seconds = self.code_resend_seconds - elapsed
                raise AuthError(
                    f"请 {wait_seconds} 秒后再发送验证码"
                )

        recent_count = self.store.count_codes_since(
            email,
            purpose,
            now - 3600,
        )

        if recent_count >= self.code_hourly_limit:
            raise AuthError("验证码发送次数过多，请稍后再试")

    def send_reset_code(self, email: str) -> int:
        """发送重置密码验证码，返回有效期秒数。

        邮箱未注册时不发送邮件，但仍返回与成功相同的有效期，
        避免向客户端暴露该邮箱是否已注册。
        """
        email = self._normalize_email(email)

        if not self._is_valid_email(email):
            raise AuthError("邮箱格式不正确")

        if not self.sender.configured:
            raise AuthError("邮件服务未配置，请检查 .env")

        now = int(time.time())
        self._ensure_can_send_code(
            email,
            _CODE_PURPOSE_RESET_PASSWORD,
            now,
        )

        if not self.store.find_account_by_email(email):
            logger.info("重置密码验证码请求：邮箱未注册，已忽略发送")
            return self.code_ttl_seconds

        code = f"{secrets.randbelow(1_000_000):06d}"
        code_hash = hash_code(code, self.code_pepper)

        self.store.invalidate_codes(
            email,
            _CODE_PURPOSE_RESET_PASSWORD,
            now,
        )

        code_id = self.store.create_code(
            email=email,
            purpose=_CODE_PURPOSE_RESET_PASSWORD,
            code_hash=code_hash,
            expires_at=now + self.code_ttl_seconds,
            created_at=now,
        )

        try:
            self.sender.send_code(
                to_email=email,
                code=code,
                ttl_seconds=self.code_ttl_seconds,
                purpose=_CODE_PURPOSE_RESET_PASSWORD,
            )
        except EmailSendError as exc:
            self.store.consume_code(code_id, now)
            raise AuthError(str(exc)) from exc

        logger.info("重置密码验证码已生成并发送")

        return self.code_ttl_seconds

    def reset_password(
        self,
        email: str,
        code: str,
        new_password: str,
    ) -> None:
        """校验重置密码验证码并更新账号密码。"""
        email = self._normalize_email(email)
        code = str(code or "").strip()

        if not self._is_valid_email(email):
            raise AuthError("邮箱格式不正确")

        self._validate_password(new_password)

        if not code:
            raise AuthError("请输入验证码")

        account = self.store.find_account_by_email(email)

        if account is None:
            # 不暴露邮箱是否注册，与验证码错误保持相同提示。
            raise AuthError("验证码错误或已过期")

        active = self.store.get_active_code(
            email,
            _CODE_PURPOSE_RESET_PASSWORD,
        )

        if active is None:
            raise AuthError("验证码错误或已过期")

        now = int(time.time())

        if int(active["expires_at"]) <= now:
            self.store.consume_code(active["id"], now)
            raise AuthError("验证码已过期，请重新获取")

        if int(active["attempts"]) >= self.code_max_attempts:
            self.store.consume_code(active["id"], now)
            raise AuthError("验证码尝试次数过多，请重新获取")

        input_hash = hash_code(code, self.code_pepper)

        if not hmac.compare_digest(
            active["code_hash"],
            input_hash,
        ):
            attempts = self.store.increment_code_attempts(
                active["id"]
            )

            if attempts >= self.code_max_attempts:
                self.store.consume_code(active["id"], now)

            raise AuthError("验证码错误或已过期")

        self.store.consume_code(active["id"], now)
        self.store.invalidate_codes(
            email,
            _CODE_PURPOSE_RESET_PASSWORD,
            now,
        )

        password_hash, salt, iterations = hash_password(new_password)

        self.store.update_password(
            account["id"],
            password_hash,
            salt,
            iterations,
        )

        logger.info(
            "账号密码已通过邮箱验证码重置："
            f"account_id={account['id']}"
        )

    # --------------------------------------------------------
    # 注册
    # --------------------------------------------------------

    def register(
        self,
        email: str,
        username: str,
        password: str,
        code: str,
    ) -> dict:
        """校验验证码并创建账号，返回公开账号信息。"""
        email = self._normalize_email(email)
        username = str(username or "").strip()
        code = str(code or "").strip()

        if not self._is_valid_email(email):
            raise AuthError("邮箱格式不正确")

        self._validate_username(username)
        self._validate_password(password)

        if not code:
            raise AuthError("请输入验证码")

        if self.store.find_account_by_email(email):
            raise AuthError("该邮箱已注册")

        username_key = username.casefold()

        if self.store.find_account_by_username_key(username_key):
            raise AuthError("用户名已被占用")

        active = self.store.get_active_code(
            email,
            _CODE_PURPOSE_REGISTER,
        )

        if active is None:
            raise AuthError("请先获取验证码")

        now = int(time.time())

        if int(active["expires_at"]) <= now:
            self.store.consume_code(active["id"], now)
            raise AuthError("验证码已过期，请重新获取")

        if int(active["attempts"]) >= self.code_max_attempts:
            self.store.consume_code(active["id"], now)
            raise AuthError("验证码尝试次数过多，请重新获取")

        input_hash = hash_code(code, self.code_pepper)

        if not hmac.compare_digest(
            active["code_hash"],
            input_hash,
        ):
            attempts = self.store.increment_code_attempts(
                active["id"]
            )

            if attempts >= self.code_max_attempts:
                self.store.consume_code(active["id"], now)

            raise AuthError("验证码错误或已过期")

        self.store.consume_code(active["id"], now)

        password_hash, salt, iterations = hash_password(password)

        try:
            account = self.store.create_account(
                email=email,
                username=username,
                username_key=username_key,
                password_hash=password_hash,
                password_salt=salt,
                password_iterations=iterations,
            )
        except sqlite3.IntegrityError as exc:
            raise AuthError("邮箱或用户名已被占用") from exc

        self.store.update_last_login(account["id"])

        logger.info(
            f"账号注册成功：account_id={account['id']}"
        )

        return self._public_account(account)

    # --------------------------------------------------------
    # 登录
    # --------------------------------------------------------

    def login(self, login: str, password: str) -> dict:
        """邮箱或用户名 + 密码登录。"""
        login = str(login or "").strip()

        if not login:
            raise AuthError("请输入邮箱或用户名")

        if not password:
            raise AuthError("请输入密码")

        account = self.store.find_account_for_login(login)

        if account is None or not verify_password(
            password,
            account["password_salt"],
            account["password_hash"],
            account["password_iterations"],
        ):
            raise AuthError("邮箱/用户名或密码错误")

        self.store.update_last_login(account["id"])

        logger.info(
            f"账号登录成功：account_id={account['id']}"
        )

        return self._public_account(account)

    # --------------------------------------------------------
    # 个人信息
    # --------------------------------------------------------

    def change_username(
        self,
        account_id: int,
        username: str,
    ) -> dict:
        """修改用户名；历史会话目录键保持不变。"""
        username = str(username or "").strip()

        self._validate_username(username)

        account = self.store.find_account_by_id(account_id)

        if account is None:
            raise AuthError("账号不存在")

        username_key = username.casefold()
        existing = self.store.find_account_by_username_key(
            username_key
        )

        if existing is not None and existing["id"] != account_id:
            raise AuthError("用户名已被占用")

        try:
            self.store.update_username(
                account_id,
                username,
                username_key,
            )
        except sqlite3.IntegrityError as exc:
            raise AuthError("用户名已被占用") from exc

        account["username"] = username
        account["username_key"] = username_key

        logger.info(
            f"账号用户名已更新：account_id={account_id}"
        )

        return self._public_account(account)

    def change_password(
        self,
        account_id: int,
        old_password: str,
        new_password: str,
    ) -> None:
        """校验原密码后修改密码。"""
        account = self.store.find_account_by_id(account_id)

        if account is None:
            raise AuthError("账号不存在")

        if not verify_password(
            old_password or "",
            account["password_salt"],
            account["password_hash"],
            account["password_iterations"],
        ):
            raise AuthError("原密码不正确")

        self._validate_password(new_password)

        password_hash, salt, iterations = hash_password(
            new_password
        )

        self.store.update_password(
            account_id,
            password_hash,
            salt,
            iterations,
        )

        logger.info(
            f"账号密码已更新：account_id={account_id}"
        )

    def update_dingtalk_identity(
        self,
        account_id: int,
        dingtalk_user_id: str,
        dingtalk_dept_id: int,
    ) -> None:
        """保存账号默认使用的钉钉 userId / 部门 ID。"""
        user_id = str(dingtalk_user_id or "").strip()

        try:
            dept_id = int(dingtalk_dept_id or 0)
        except (TypeError, ValueError):
            dept_id = 0

        if dept_id < 0:
            dept_id = 0

        self.store.update_dingtalk_identity(
            account_id,
            user_id,
            dept_id,
        )

        logger.info(
            f"账号钉钉身份已更新：account_id={account_id}"
        )

    # --------------------------------------------------------
    # 内部工具
    # --------------------------------------------------------

    @staticmethod
    def _normalize_email(email: str) -> str:
        return str(email or "").strip().lower()

    @staticmethod
    def _is_valid_email(email: str) -> bool:
        return bool(_EMAIL_PATTERN.fullmatch(email))

    @staticmethod
    def _validate_username(username: str) -> None:
        if not (2 <= len(username) <= 32):
            raise AuthError("用户名长度需为 2~32 个字符")

        if not all(
            ch.isalnum() or ch in "_-"
            for ch in username
        ):
            raise AuthError(
                "用户名只能包含文字、数字、下划线和短横线"
            )

    @staticmethod
    def _validate_password(password: str) -> None:
        if not isinstance(password, str) or not (
            8 <= len(password) <= 128
        ):
            raise AuthError("密码长度需为 8~128 个字符")

    @staticmethod
    def _public_account(account: dict) -> dict:
        return {
            "account_id": account["id"],
            "email": account["email"],
            "username": account["username"],
            "history_key": account.get(
                "history_key",
                make_history_key(
                    account["id"],
                    account["username"],
                ),
            ),
            "dingtalk_user_id": str(
                account.get("dingtalk_user_id") or ""
            ).strip(),
            "dingtalk_dept_id": int(
                account.get("dingtalk_dept_id") or 0
            ),
        }
