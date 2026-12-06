from dataclasses import dataclass
from typing import Protocol


@dataclass
class EmailMessage:
    to: str
    subject: str
    html: str
    text: str = ""


class EmailSender(Protocol):
    def send(self, message: EmailMessage) -> None: ...
