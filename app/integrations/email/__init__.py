"""One entry point for sending email.

Only services/email_queue.py calls send_email(). The rest of the app
calls queue_email(), so nobody waits for the email server.
"""

from functools import lru_cache

from app.core.config import settings
from app.integrations.email.base import EmailMessage, EmailSender
from app.integrations.email.console_sender import ConsoleEmailSender
from app.integrations.email.resend_sender import ResendEmailSender
from app.integrations.email.smtp_sender import SmtpEmailSender


@lru_cache
def get_email_sender() -> EmailSender:
    if settings.email_provider == "smtp":
        return SmtpEmailSender(
            host=settings.smtp_host,
            port=settings.smtp_port,
            username=settings.smtp_username,
            password=settings.smtp_password,
            use_tls=settings.smtp_use_tls,
            sender=settings.email_from,
        )
    if settings.email_provider == "resend":
        return ResendEmailSender(
            api_key=settings.resend_api_key,
            sender=settings.email_from,
        )
    return ConsoleEmailSender()


def send_email(
    to: str,
    subject: str,
    html: str,
    text: str = "",
    key: str = "",
) -> None:
    get_email_sender().send(
        EmailMessage(to=to, subject=subject, html=html, text=text, key=key)
    )
