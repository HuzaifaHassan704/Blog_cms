"""Sending e-mail. Without SMTP_HOST the message is only logged and kept in `outbox`."""

import logging
import smtplib
from collections import deque
from email.message import EmailMessage

from app.config import get_settings

logger = logging.getLogger("blog.mail")

# The most recent messages that were not sent over SMTP (used by tests and local development).
outbox: deque[dict] = deque(maxlen=200)


def send_email(to: str, subject: str, text: str, unsubscribe_url: str | None = None) -> bool:
    """Send a plain-text e-mail. Returns True when handed to an SMTP server."""
    settings = get_settings()
    if not settings.smtp_host:
        outbox.append({"to": to, "subject": subject, "text": text})
        logger.info("E-mail not sent (SMTP_HOST is not set): %s", subject)
        return False

    message = EmailMessage()
    message["From"] = settings.smtp_from
    message["To"] = to
    message["Subject"] = subject
    if unsubscribe_url:
        message["List-Unsubscribe"] = f"<{unsubscribe_url}>"
    message.set_content(text)

    with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=15) as smtp:
        if settings.smtp_starttls:
            smtp.starttls()
        if settings.smtp_user:
            smtp.login(settings.smtp_user, settings.smtp_password or "")
        smtp.send_message(message)
    return True
