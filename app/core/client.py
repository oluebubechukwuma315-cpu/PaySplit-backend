from dataclasses import dataclass


@dataclass
class ClientInfo:
    """Where a request came from, for the audit log."""

    ip: str | None = None
    user_agent: str | None = None
