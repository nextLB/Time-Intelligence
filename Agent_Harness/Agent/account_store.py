"""账号、邮箱验证码与密码哈希的 SQLite 存储。"""

import hashlib
import hmac
import logging
import secrets
import sqlite3
import threading
import time
from pathlib import Path


logger = logging.getLogger("agent_engine")


PASSWORD_ITERATIONS = 600_000
PASSWORD_SALT_BYTES = 16


def hash_password(password: str) -> tuple[str, str, int]:
    """返回 (password_hash, salt, iterations)。"""
    salt = secrets.token_bytes(PASSWORD_SALT_BYTES)

    digest = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        salt,
        PASSWORD_ITERATIONS,
    )

    return digest.hex(), salt.hex(), PASSWORD_ITERATIONS


def verify_password(
    password: str,
    salt_hex: str,
    expected_hash: str,
    iterations: int,
) -> bool:
    """校验密码，异常输入一律返回 False。"""
    try:
        salt = bytes.fromhex(salt_hex)
        digest = hashlib.pbkdf2_hmac(
            "sha256",
            password.encode("utf-8"),
            salt,
            int(iterations),
        )
    except (TypeError, ValueError):
        return False

    return hmac.compare_digest(digest.hex(), expected_hash)


def hash_code(code: str, pepper: str) -> str:
    """用 pepper 对验证码做 HMAC，避免明文存库。"""
    return hmac.new(
        pepper.encode("utf-8"),
        code.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def make_history_key(account_id: int, username: str) -> str:
    """生成安全、可读的历史会话目录名。"""
    safe = "".join(
        ch if (ch.isalnum() or ch == "_") else "_"
        for ch in username
    )

    safe = safe.strip("_")[:32] or "user"

    return f"u{account_id}_{safe}"


class AccountStore:
    """账号与验证码的 SQLite 存储。

    引擎是多线程的，因此使用一个共享连接 + 线程锁。
    """

    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)

        self._lock = threading.Lock()
        self._conn = sqlite3.connect(
            str(self.db_path),
            check_same_thread=False,
            timeout=10,
        )
        self._conn.row_factory = sqlite3.Row

        self._init_schema()

    # --------------------------------------------------------
    # 建表
    # --------------------------------------------------------

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA foreign_keys=ON")
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS accounts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    email TEXT NOT NULL COLLATE NOCASE UNIQUE,
                    username TEXT NOT NULL,
                    username_key TEXT NOT NULL UNIQUE,
                    password_hash TEXT NOT NULL,
                    password_salt TEXT NOT NULL,
                    password_iterations INTEGER NOT NULL,
                    history_key TEXT NOT NULL DEFAULT '',
                    dingtalk_user_id TEXT NOT NULL DEFAULT '',
                    dingtalk_dept_id INTEGER NOT NULL DEFAULT 0,
                    created_at INTEGER NOT NULL,
                    last_login_at INTEGER
                );

                CREATE TABLE IF NOT EXISTS email_codes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    email TEXT NOT NULL COLLATE NOCASE,
                    purpose TEXT NOT NULL,
                    code_hash TEXT NOT NULL,
                    expires_at INTEGER NOT NULL,
                    attempts INTEGER NOT NULL DEFAULT 0,
                    consumed_at INTEGER,
                    created_at INTEGER NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_email_codes_lookup
                ON email_codes(email, purpose, consumed_at);
                """
            )

            # 兼容旧数据库：补充 history_key 并回填已有账号
            columns = {
                row[1]
                for row in self._conn.execute(
                    "PRAGMA table_info(accounts)"
                )
            }

            if "history_key" not in columns:
                self._conn.execute(
                    """
                    ALTER TABLE accounts
                    ADD COLUMN history_key TEXT NOT NULL DEFAULT ''
                    """
                )

            if "dingtalk_user_id" not in columns:
                self._conn.execute(
                    """
                    ALTER TABLE accounts
                    ADD COLUMN dingtalk_user_id TEXT NOT NULL DEFAULT ''
                    """
                )

            if "dingtalk_dept_id" not in columns:
                self._conn.execute(
                    """
                    ALTER TABLE accounts
                    ADD COLUMN dingtalk_dept_id INTEGER NOT NULL DEFAULT 0
                    """
                )

            rows = self._conn.execute(
                """
                SELECT id, username
                FROM accounts
                WHERE history_key = ''
                """
            ).fetchall()

            for row in rows:
                self._conn.execute(
                    """
                    UPDATE accounts
                    SET history_key = ?
                    WHERE id = ?
                    """,
                    (
                        make_history_key(row["id"], row["username"]),
                        row["id"],
                    ),
                )

            self._conn.commit()

    # --------------------------------------------------------
    # 账号查询
    # --------------------------------------------------------

    def find_account_by_email(self, email: str) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM accounts WHERE email = ?",
                (email,),
            ).fetchone()

        return dict(row) if row else None

    def find_account_by_username_key(
        self,
        username_key: str,
    ) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM accounts WHERE username_key = ?",
                (username_key,),
            ).fetchone()

        return dict(row) if row else None

    def find_account_for_login(self, login: str) -> dict | None:
        login = login.strip()

        if "@" in login:
            return self.find_account_by_email(login.lower())

        return self.find_account_by_username_key(login.casefold())

    def create_account(
        self,
        email: str,
        username: str,
        username_key: str,
        password_hash: str,
        password_salt: str,
        password_iterations: int,
    ) -> dict:
        now = int(time.time())

        with self._lock:
            try:
                cursor = self._conn.execute(
                    """
                    INSERT INTO accounts (
                        email,
                        username,
                        username_key,
                        password_hash,
                        password_salt,
                        password_iterations,
                        created_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        email,
                        username,
                        username_key,
                        password_hash,
                        password_salt,
                        password_iterations,
                        now,
                    ),
                )

                account_id = cursor.lastrowid
                history_key = make_history_key(
                    account_id,
                    username,
                )

                self._conn.execute(
                    """
                    UPDATE accounts
                    SET history_key = ?
                    WHERE id = ?
                    """,
                    (history_key, account_id),
                )

                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise

        return {
            "id": account_id,
            "email": email,
            "username": username,
            "history_key": history_key,
            "dingtalk_user_id": "",
            "dingtalk_dept_id": 0,
            "created_at": now,
            "last_login_at": None,
        }

    def find_account_by_id(self, account_id: int) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM accounts WHERE id = ?",
                (account_id,),
            ).fetchone()

        return dict(row) if row else None

    def update_username(
        self,
        account_id: int,
        username: str,
        username_key: str,
    ) -> None:
        with self._lock:
            self._conn.execute(
                """
                UPDATE accounts
                SET username = ?, username_key = ?
                WHERE id = ?
                """,
                (username, username_key, account_id),
            )
            self._conn.commit()

    def update_password(
        self,
        account_id: int,
        password_hash: str,
        password_salt: str,
        password_iterations: int,
    ) -> None:
        with self._lock:
            self._conn.execute(
                """
                UPDATE accounts
                SET password_hash = ?,
                    password_salt = ?,
                    password_iterations = ?
                WHERE id = ?
                """,
                (
                    password_hash,
                    password_salt,
                    password_iterations,
                    account_id,
                ),
            )
            self._conn.commit()

    def update_last_login(self, account_id: int) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE accounts SET last_login_at = ? WHERE id = ?",
                (int(time.time()), account_id),
            )
            self._conn.commit()

    def update_dingtalk_identity(
        self,
        account_id: int,
        dingtalk_user_id: str,
        dingtalk_dept_id: int,
    ) -> None:
        """保存账号默认使用的钉钉 userId / 部门 ID。"""
        with self._lock:
            self._conn.execute(
                """
                UPDATE accounts
                SET dingtalk_user_id = ?,
                    dingtalk_dept_id = ?
                WHERE id = ?
                """,
                (
                    dingtalk_user_id,
                    dingtalk_dept_id,
                    account_id,
                ),
            )
            self._conn.commit()

    # --------------------------------------------------------
    # 邮箱验证码
    # --------------------------------------------------------

    def invalidate_codes(
        self,
        email: str,
        purpose: str,
        now: int,
    ) -> None:
        with self._lock:
            self._conn.execute(
                """
                UPDATE email_codes
                SET consumed_at = ?
                WHERE email = ? AND purpose = ? AND consumed_at IS NULL
                """,
                (now, email, purpose),
            )
            self._conn.commit()

    def create_code(
        self,
        email: str,
        purpose: str,
        code_hash: str,
        expires_at: int,
        created_at: int,
    ) -> int:
        with self._lock:
            cursor = self._conn.execute(
                """
                INSERT INTO email_codes (
                    email,
                    purpose,
                    code_hash,
                    expires_at,
                    created_at
                )
                VALUES (?, ?, ?, ?, ?)
                """,
                (email, purpose, code_hash, expires_at, created_at),
            )
            self._conn.commit()

        return int(cursor.lastrowid)

    def get_active_code(
        self,
        email: str,
        purpose: str,
    ) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                """
                SELECT *
                FROM email_codes
                WHERE email = ? AND purpose = ? AND consumed_at IS NULL
                ORDER BY id DESC
                LIMIT 1
                """,
                (email, purpose),
            ).fetchone()

        return dict(row) if row else None

    def increment_code_attempts(self, code_id: int) -> int:
        with self._lock:
            self._conn.execute(
                """
                UPDATE email_codes
                SET attempts = attempts + 1
                WHERE id = ?
                """,
                (code_id,),
            )
            self._conn.commit()

            row = self._conn.execute(
                "SELECT attempts FROM email_codes WHERE id = ?",
                (code_id,),
            ).fetchone()

        return int(row["attempts"]) if row else 0

    def consume_code(self, code_id: int, now: int) -> None:
        with self._lock:
            self._conn.execute(
                """
                UPDATE email_codes
                SET consumed_at = ?
                WHERE id = ?
                """,
                (now, code_id),
            )
            self._conn.commit()

    def get_last_code_created_at(
        self,
        email: str,
        purpose: str,
    ) -> int | None:
        with self._lock:
            row = self._conn.execute(
                """
                SELECT MAX(created_at) AS last_created_at
                FROM email_codes
                WHERE email = ? AND purpose = ?
                """,
                (email, purpose),
            ).fetchone()

        if not row or row["last_created_at"] is None:
            return None

        return int(row["last_created_at"])

    def count_codes_since(
        self,
        email: str,
        purpose: str,
        since: int,
    ) -> int:
        with self._lock:
            row = self._conn.execute(
                """
                SELECT COUNT(*) AS total
                FROM email_codes
                WHERE email = ? AND purpose = ? AND created_at >= ?
                """,
                (email, purpose, since),
            ).fetchone()

        return int(row["total"]) if row else 0
