"""SMTP delivery for authserver email verification.

Standard library only (``smtplib`` + ``email``): the verification feature adds no
third-party dependency. The SMTP password / authorization code is read from the
file named by ``email_verification.smtp_password_file`` (like the shared service
token), so the secret never lives in YAML or version control.
"""

import os
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formataddr

from auth_config import config


def _cfg():
    return config.get("email_verification") or {}


def smtp_password():
    """Read the SMTP password from its file; ``None`` when missing/empty."""
    path = _cfg().get("smtp_password_path")
    if path and os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as handle:
                return handle.read().strip()
        except OSError:
            return None
    return None


def _open_connection(cfg):
    host = cfg["smtp_host"]
    port = int(cfg["smtp_port"])
    encryption = (cfg.get("smtp_encryption") or "ssl").lower()
    timeout = 20
    if encryption == "ssl":
        return smtplib.SMTP_SSL(
            host, port, timeout=timeout, context=ssl.create_default_context()
        )
    server = smtplib.SMTP(host, port, timeout=timeout)
    if encryption == "starttls":
        server.ehlo()
        server.starttls(context=ssl.create_default_context())
        server.ehlo()
    return server


def _message(to_email, code, unsubscribe_url, ttl_seconds):
    cfg = _cfg()
    from_name = cfg.get("smtp_from_name") or "Data-Copilot"
    from_addr = cfg["smtp_from_address"]
    minutes = max(1, int(ttl_seconds) // 60)

    text = (
        f"您的邮箱验证码是：{code}\n\n"
        f"该验证码 {minutes} 分钟内有效，请勿泄露给他人。\n\n"
        "若非本人操作，请忽略本邮件。\n"
        f"不想再收到此类邮件？点击退订：{unsubscribe_url}\n"
    )
    html = (
        '<div style="font-family:sans-serif;font-size:14px;color:#222">'
        "<p>您的邮箱验证码是：</p>"
        f'<p style="font-size:28px;font-weight:bold;letter-spacing:4px">{code}</p>'
        f"<p>该验证码 {minutes} 分钟内有效，请勿泄露给他人。</p>"
        "<p>若非本人操作，请忽略本邮件。</p>"
        '<p style="color:#888">不想再收到此类邮件？'
        f'<a href="{unsubscribe_url}">点击退订</a></p>'
        "</div>"
    )

    message = EmailMessage()
    message["From"] = formataddr((from_name, from_addr))
    message["To"] = to_email
    message["Subject"] = "【Data-Copilot】邮箱验证码"
    message.set_content(text)
    message.add_alternative(html, subtype="html")
    return message


def send_verification_code(to_email, code, unsubscribe_url, ttl_seconds):
    """Send a verification-code mail; raises on any SMTP failure."""
    cfg = _cfg()
    message = _message(to_email, code, unsubscribe_url, ttl_seconds)
    server = _open_connection(cfg)
    try:
        username = (cfg.get("smtp_username") or "").strip()
        if username:
            server.login(username, smtp_password() or "")
        server.send_message(message)
    finally:
        try:
            server.quit()
        except Exception:
            pass
