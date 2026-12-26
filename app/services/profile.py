from sqlalchemy.orm import Session

from app.core.client import ClientInfo
from app.core.errors import AppError
from app.models.user import User
from app.schemas.profile import NameUpdateRequest, ProfileUpdateRequest
from app.services.audit import audit
from app.services.auth import record_audit
from app.services.kyc import has_kyc_started, is_name_checked


def update_profile(
    db: Session,
    user: User,
    data: ProfileUpdateRequest,
    ip: str | None = None,
    user_agent: str | None = None,
) -> User:
    if user.country != data.country and has_kyc_started(db, user):
        raise AppError(
            409,
            "profile_locked",
            "Country cannot be changed after KYC has started.",
        )

    user.country = data.country
    user.phone_number = data.phone_number

    record_audit(
        db,
        action="profile_updated",
        user_id=user.id,
        ip=ip,
        user_agent=user_agent,
    )

    db.commit()
    db.refresh(user)

    return user


def update_name(
    db: Session,
    user: User,
    data: NameUpdateRequest,
    client: ClientInfo,
) -> User:
    # KYC locks the user too, before it compares the name. So either it
    # sees the new name, or we see its decision.
    db.refresh(user, with_for_update=True)

    changes = {
        field: value
        for field, value in data.model_dump(exclude_unset=True).items()
        if value != getattr(user, field)
    }

    if changes and is_name_checked(db, user):
        raise AppError(
            409,
            "name_locked",
            "Your name can't be changed after your identity was checked.",
        )

    for field, value in changes.items():
        setattr(user, field, value)

    if changes:
        audit(db, "name_updated", user, client)

    db.commit()
    return user
