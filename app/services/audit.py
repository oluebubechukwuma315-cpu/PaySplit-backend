from sqlalchemy.orm import Session

from app.core.client import ClientInfo
from app.models.user import User
from app.services.auth import record_audit


def audit(db: Session, action: str, user: User, client: ClientInfo) -> None:
    """Note what this user did, and from where. The caller commits."""
    record_audit(
        db,
        action=action,
        user_id=user.id,
        ip=client.ip,
        user_agent=client.user_agent,
    )
