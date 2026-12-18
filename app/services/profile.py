from sqlalchemy.orm import Session

from app.core.errors import AppError
from app.models.user import User
from app.schemas.profile import ProfileUpdateRequest
from app.services.auth import record_audit
from app.services.kyc import has_kyc_started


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
