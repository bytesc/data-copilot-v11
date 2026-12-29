"""SMTP delivery for authserver email verification.

Standard library only (``smtplib`` + ``email``): the verification feature adds no
third-party dependency. The SMTP password / authorization code is read from the
file named by ``email_verification.smtp_password_file`` (like the shared service
token), so the secret never lives in YAML or version control.
"""

import html
import os
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formataddr

from auth_config import config


# --------------------------------------------------------------------------
# Email content (bilingual, English first). Edit here to change the wording.
# Placeholders: {greeting} (optional "Hi <username>," line, empty when the
# username is unknown), {code} (verification code), {minutes} (validity in
# minutes), {unsubscribe_url} (one-click unsubscribe link). SUBJECT/TEXT_BODY/
# HTML_BODY are the only content definitions; the send path below just fills
# them in.
# --------------------------------------------------------------------------

SUBJECT = "[Data-Copilot] Verification code / 邮箱验证码"

TEXT_BODY = (
    "{greeting}"
    "Your Data-Copilot verification code is: {code}\n"
    "\n"
    "This code is valid for {minutes} minutes. Do not share it with anyone.\n"
    "If you did not request this, please ignore this email.\n"
    "No longer wish to receive these emails? Unsubscribe: {unsubscribe_url}\n"
    "\n"
    "---\n"
    "\n"
    "您的 Data-Copilot 邮箱验证码是：{code}\n"
    "\n"
    "该验证码 {minutes} 分钟内有效，请勿泄露给他人。\n"
    "若非本人操作，请忽略本邮件。\n"
    "不想再收到此类邮件？点击退订：{unsubscribe_url}\n"
)

HTML_BODY = (
    '<div style="font-family:sans-serif;font-size:14px;color:#222">'
    "{greeting}"
    "<p>Your Data-Copilot verification code is:</p>"
    '<p style="font-size:28px;font-weight:bold;letter-spacing:4px">{code}</p>'
    "<p>This code is valid for {minutes} minutes. Do not share it with anyone.</p>"
    "<p>If you did not request this, please ignore this email.</p>"
    '<p style="color:#888">No longer wish to receive these emails? '
    '<a href="{unsubscribe_url}">Unsubscribe</a></p>'
    '<hr style="border:none;border-top:1px solid #ddd;margin:16px 0">'
    "<p>您的 Data-Copilot 邮箱验证码是：</p>"
    '<p style="font-size:28px;font-weight:bold;letter-spacing:4px">{code}</p>'
    "<p>该验证码 {minutes} 分钟内有效，请勿泄露给他人。</p>"
    "<p>若非本人操作，请忽略本邮件。</p>"
    '<p style="color:#888">不想再收到此类邮件？'
    '<a href="{unsubscribe_url}">点击退订</a></p>'
    "</div>"
)

# --------------------------------------------------------------------------
# Password-reset content (bilingual, English first). Transactional mail: NO
# unsubscribe link, distinct subject so it is never confused with the
# registration code. Placeholders: {greeting}, {code}, {minutes}.
# --------------------------------------------------------------------------

RESET_SUBJECT = "[Data-Copilot] Password reset code / 密码重置验证码"

RESET_TEXT_BODY = (
    "{greeting}"
    "Your Data-Copilot password reset code is: {code}\n"
    "\n"
    "This code is valid for {minutes} minutes. Do not share it with anyone.\n"
    "If you did not request a password reset, please ignore this email; "
    "your password will not change.\n"
    "\n"
    "---\n"
    "\n"
    "您的 Data-Copilot 密码重置验证码是：{code}\n"
    "\n"
    "该验证码 {minutes} 分钟内有效，请勿泄露给他人。\n"
    "若非本人操作，请忽略本邮件，您的密码不会改变。\n"
)

RESET_HTML_BODY = (
    '<div style="font-family:sans-serif;font-size:14px;color:#222">'
    "{greeting}"
    "<p>Your Data-Copilot password reset code is:</p>"
    '<p style="font-size:28px;font-weight:bold;letter-spacing:4px">{code}</p>'
    "<p>This code is valid for {minutes} minutes. Do not share it with anyone.</p>"
    "<p>If you did not request a password reset, please ignore this email; "
    "your password will not change.</p>"
    '<hr style="border:none;border-top:1px solid #ddd;margin:16px 0">'
    "<p>您的 Data-Copilot 密码重置验证码是：</p>"
    '<p style="font-size:28px;font-weight:bold;letter-spacing:4px">{code}</p>'
    "<p>该验证码 {minutes} 分钟内有效，请勿泄露给他人。</p>"
    "<p>若非本人操作，请忽略本邮件，您的密码不会改变。</p>"
    "</div>"
)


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


def _greetings(username):
    """Return the ``{greeting}`` substitution for both bodies.

    The greeting is optional: when the username is unknown (empty/blank) it
    resolves to an empty string so the mail is identical to the pre-greeting
    wording. The value is escaped for the HTML body.
    """
    name = (username or "").strip()
    if not name:
        return {"text": "", "html": ""}
    escaped = html.escape(name)
    return {
        "text": f"Hi {name},\n\n",
        "html": f"<p>Hi {escaped},</p>",
    }


def _message(to_email, code, unsubscribe_url, ttl_seconds, username=""):
    cfg = _cfg()
    from_name = cfg.get("smtp_from_name") or "Data-Copilot"
    from_addr = cfg["smtp_from_address"]
    minutes = max(1, int(ttl_seconds) // 60)
    greeting = _greetings(username)

    text = TEXT_BODY.format(
        greeting=greeting["text"], code=code, minutes=minutes,
        unsubscribe_url=unsubscribe_url,
    )
    html_body = HTML_BODY.format(
        greeting=greeting["html"], code=code, minutes=minutes,
        unsubscribe_url=unsubscribe_url,
    )

    message = EmailMessage()
    message["From"] = formataddr((from_name, from_addr))
    message["To"] = to_email
    message["Subject"] = SUBJECT
    message.set_content(text)
    message.add_alternative(html_body, subtype="html")
    return message


def send_verification_code(to_email, code, unsubscribe_url, ttl_seconds, username=""):
    """Send a verification-code mail; raises on any SMTP failure."""
    cfg = _cfg()
    message = _message(to_email, code, unsubscribe_url, ttl_seconds, username)
    server = _open_connection(cfg)
    try:
        smtp_user = (cfg.get("smtp_username") or "").strip()
        if smtp_user:
            server.login(smtp_user, smtp_password() or "")
        server.send_message(message)
    finally:
        try:
            server.quit()
        except Exception:
            pass


def _reset_message(to_email, code, ttl_seconds, username=""):
    cfg = _cfg()
    from_name = cfg.get("smtp_from_name") or "Data-Copilot"
    from_addr = cfg["smtp_from_address"]
    minutes = max(1, int(ttl_seconds) // 60)
    greeting = _greetings(username)

    text = RESET_TEXT_BODY.format(
        greeting=greeting["text"], code=code, minutes=minutes,
    )
    html_body = RESET_HTML_BODY.format(
        greeting=greeting["html"], code=code, minutes=minutes,
    )

    message = EmailMessage()
    message["From"] = formataddr((from_name, from_addr))
    message["To"] = to_email
    message["Subject"] = RESET_SUBJECT
    message.set_content(text)
    message.add_alternative(html_body, subtype="html")
    return message


def send_password_reset_code(to_email, code, ttl_seconds, username=""):
    """Send a password-reset code mail; raises on any SMTP failure."""
    cfg = _cfg()
    message = _reset_message(to_email, code, ttl_seconds, username)
    server = _open_connection(cfg)
    try:
        smtp_user = (cfg.get("smtp_username") or "").strip()
        if smtp_user:
            server.login(smtp_user, smtp_password() or "")
        server.send_message(message)
    finally:
        try:
            server.quit()
        except Exception:
            pass
