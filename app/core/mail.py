"""Plain-text mail through the SMTP server in the settings (SMTP_HOST and friends)."""

from __future__ import annotations

import smtplib
from email.message import EmailMessage

from app.core.config import settings

SMTP_TIMEOUT_SECONDS = 10


def mail_configured() -> bool:
    return bool(settings.SMTP_HOST and settings.SMTP_FROM)


def send_mail(to: str, subject: str, body: str) -> None:
    """Send one message; raises ``smtplib.SMTPException`` or ``OSError`` when it cannot be delivered to the server."""
    message = EmailMessage()
    message["From"] = settings.SMTP_FROM
    message["To"] = to
    message["Subject"] = subject
    message.set_content(body)
    with smtplib.SMTP(settings.SMTP_HOST, settings.SMTP_PORT, timeout=SMTP_TIMEOUT_SECONDS) as smtp:
        if settings.SMTP_STARTTLS:
            smtp.starttls()
        if settings.SMTP_USERNAME:
            smtp.login(settings.SMTP_USERNAME, settings.SMTP_PASSWORD.get_secret_value())
        smtp.send_message(message)
