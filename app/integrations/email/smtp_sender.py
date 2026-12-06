import smtplib
from email.message import EmailMessage as MimeMessage

from app.integrations.email.base import EmailMessage


class SmtpEmailSender:
    """Works with any SMTP server: Mailpit (local), Brevo, Gmail, etc."""

    def __init__(
        self,
        host: str,
        port: int,
        username: str,
        password: str,
        use_tls: bool,
        sender: str,
    ):
        self.host, self.port = host, port
        self.username, self.password = username, password
        self.use_tls, self.sender = use_tls, sender

    def send(self, message: EmailMessage) -> None:
        mime = MimeMessage()
        mime["From"] = self.sender
        mime["To"] = message.to
        mime["Subject"] = message.subject
        mime.set_content(message.text or "This email needs an HTML-capable client.")
        mime.add_alternative(message.html, subtype="html")

        with smtplib.SMTP(self.host, self.port, timeout=10) as smtp:
            if self.use_tls:
                smtp.starttls()
            if self.username:
                smtp.login(self.username, self.password)
            smtp.send_message(mime)
