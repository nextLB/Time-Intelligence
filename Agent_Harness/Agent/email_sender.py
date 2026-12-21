"""通过 SMTP 发送注册验证码邮件。"""

import logging
import smtplib
from email.message import EmailMessage

from version.version_info import PRODUCT_NAME


logger = logging.getLogger("agent_engine")


class EmailSendError(Exception):
    """邮件发送失败。"""


class EmailSender:
    """SMTP 邮件发送器。

    支持 465 端口的 SMTP_SSL，以及 587 端口的 STARTTLS。
    """

    def __init__(
        self,
        host: str,
        port: int,
        use_ssl: bool,
        user: str,
        auth_code: str,
        from_addr: str,
        timeout: int = 10,
    ):
        self.host = host
        self.port = int(port)
        self.use_ssl = use_ssl
        self.user = user
        self.auth_code = auth_code
        self.from_addr = from_addr or user
        self.timeout = int(timeout)

    @property
    def configured(self) -> bool:
        return bool(
            self.host
            and self.user
            and self.auth_code
        )

    def send_code(
        self,
        to_email: str,
        code: str,
        ttl_seconds: int,
        purpose: str = "register",
    ) -> None:
        """发送验证码邮件；失败时抛出 EmailSendError。"""
        if not self.configured:
            raise EmailSendError("邮件服务未配置")

        minutes = max(1, int(ttl_seconds) // 60)

        message = EmailMessage()
        message["From"] = self.from_addr
        message["To"] = to_email

        if purpose == "reset_password":
            message["Subject"] = f"{PRODUCT_NAME} 重置密码验证码"
            message.set_content(
                "你好：\n\n"
                f"你正在重置 {PRODUCT_NAME} 账号密码，验证码是：{code}\n\n"
                f"验证码 {minutes} 分钟内有效，请勿泄露给他人。\n"
                "如果这不是你的操作，请忽略本邮件，你的密码不会被修改。\n"
            )
        else:
            message["Subject"] = f"{PRODUCT_NAME} 注册验证码"
            message.set_content(
                "你好：\n\n"
                f"你的注册验证码是：{code}\n\n"
                f"验证码 {minutes} 分钟内有效，请勿泄露给他人。\n"
                "如果这不是你的操作，请忽略本邮件。\n"
            )

        try:
            if self.use_ssl:
                client = smtplib.SMTP_SSL(
                    self.host,
                    self.port,
                    timeout=self.timeout,
                )
            else:
                client = smtplib.SMTP(
                    self.host,
                    self.port,
                    timeout=self.timeout,
                )

            with client:
                if not self.use_ssl:
                    client.starttls()

                client.login(self.user, self.auth_code)
                client.send_message(message)
        except (smtplib.SMTPException, OSError) as exc:
            logger.exception("发送验证码邮件失败")
            raise EmailSendError(
                "验证码邮件发送失败，请稍后重试"
            ) from exc

        logger.info("验证码邮件已发送")
