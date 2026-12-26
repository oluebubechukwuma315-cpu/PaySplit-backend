import httpx

from app.integrations.email.base import EmailMessage


class ResendEmailSender:
    """Sends through Resend's HTTP API.

    Docs: https://resend.com/docs/api-reference/emails/send-email
    """

    def __init__(self, api_key: str, sender: str):
        self.api_key, self.sender = api_key, sender

    def send(self, message: EmailMessage) -> None:
        headers = {"Authorization": f"Bearer {self.api_key}"}
        if message.key:
            # Resend sends it once, however often we ask within 24 hours.
            headers["Idempotency-Key"] = message.key

        response = httpx.post(
            "https://api.resend.com/emails",
            headers=headers,
            json={
                "from": self.sender,
                "to": [message.to],
                "subject": message.subject,
                "html": message.html,
                "text": message.text or None,
            },
            timeout=10,
        )
        response.raise_for_status()
