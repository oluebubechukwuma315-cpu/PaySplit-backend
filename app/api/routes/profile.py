
from fastapi import APIRouter, Request
from sqlalchemy import select

from app.api.deps import CurrentUser, DbSession
from app.core.errors import AppError
from app.models.kyc_verification import KycVerification
from app.schemas.auth import ProfileOut, ProfileUpdateRequest
from app.services.auth import record_audit

router = APIRouter(prefix="/profile", tags=["profile"])


@router.get("", response_model=ProfileOut)
def get_profile(current: CurrentUser):
    return current.user


@router.put("", response_model=ProfileOut)
def update_profile(
    request: Request,
    body: ProfileUpdateRequest,
    current: CurrentUser,
    db: DbSession,
):
    user = current.user

    verification = db.scalar(
        select(KycVerification).where(
            KycVerification.user_id == user.id
        )
    )

    if (
        verification is not None
        and verification.status != "not_started"
        and user.country != body.country
    ):
        raise AppError(
            409,
            "profile_locked",
            "Country cannot be changed after KYC has started.",
        )

    user.country = body.country
    user.phone_number = body.phone_number

    ip = request.client.host if request.client else None
    user_agent = request.headers.get("user-agent")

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
