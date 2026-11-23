"""Transactional email (verification, password reset, invites) over SMTP.

Without SMTP configured (development), messages are logged instead so links
can be copied from the server log; invite links are also shown to admins.
"""

from __future__ import annotations

import logging
import smtplib
import ssl
from email.message import EmailMessage

from .config import Settings

log = logging.getLogger("brain_cloud.mail")
OUTBOX: list[EmailMessage] = []  # last messages, for tests and the dev console


def send(settings: Settings, to: str, subject: str, body: str) -> bool:
    subject = " ".join(str(subject).split())[:200]  # no header injection via user-supplied text
    msg = EmailMessage()
    msg["From"] = settings.mail_from or f"no-reply@{settings.base_url.split('//')[-1].split('/')[0]}"
    msg["To"] = to
    msg["Subject"] = f"{settings.site_name}: {subject}"
    msg.set_content(body + f"\n\n-- \n{settings.site_name}\n{settings.base_url}\n")
    OUTBOX.append(msg)
    del OUTBOX[:-50]
    if not settings.smtp_enabled:
        if settings.production:
            # Never log bodies in production: they contain password-reset and invitation links.
            log.error("SMTP not configured; email to %s not sent (subject: %s)", to, subject)
        else:
            log.warning("SMTP not configured; email to %s not sent. Subject: %s\n%s", to, subject, body)
        return False
    try:
        if settings.smtp_port == 465:
            server = smtplib.SMTP_SSL(settings.smtp_host, settings.smtp_port, context=ssl.create_default_context(), timeout=15)
        else:
            server = smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=15)
            if settings.smtp_starttls:
                server.starttls(context=ssl.create_default_context())
        with server:
            if settings.smtp_user:
                server.login(settings.smtp_user, settings.smtp_password)
            server.send_message(msg)
        return True
    except (OSError, smtplib.SMTPException) as exc:
        log.error("sending email to %s failed: %s", to, exc)
        return False
