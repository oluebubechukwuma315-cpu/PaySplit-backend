import logging

from app.integrations.email.base import EmailMessage

logger = logging.getLogger(__name__)


class ConsoleEmailSender:
    """Prints emails to the log. Used in tests and when no provider is set up yet."""

    def send(self, message: EmailMessage) -> None:
        logger.info(
            "EMAIL to=%s subject=%s\n%s",
            message.to,
            message.subject,
            message.text or message.html,
        )
