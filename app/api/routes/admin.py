
from datetime import UTC, datetime
from typing import Literal

from fastapi import APIRouter
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.api.deps import AdminUser, DbSession
from app.core.errors import AppError
from app.models.kyc_verification import KycVerification
from app.services.auth import record_audit, safe_send_email

router = APIRouter(prefix="/admin", tags=["Admin"])


class KycReviewRequest(BaseModel):
    decision: Literal["approve", "reject"]


@router.get("/dashboard")
def admin_dashboard(admin: AdminUser):
    return {
        "message": "Welcome to the admin dashboard",
        "admin_id": str(admin.user.id),
    }


@router.post("/kyc/{user_id}/review")
def review_kyc(
    user_id: str,
    body: KycReviewRequest,
    admin: AdminUser,
    db: DbSession,
):
    verification = db.scalar(
        select(KycVerification)
        .where(KycVerification.user_id == user_id)
        .with_for_update()
    )

    if (
        verification is None
        or verification.status != "pending_review"
    ):
        raise AppError(
            404,
            "kyc_review_not_found",
            "No pending KYC review was found for this user.",
        )

    user = verification_user = db.get(
        __import__("app.models.user", fromlist=["User"]).User,
        user_id,
    )

    if verification_user is None:
        raise AppError(
            404,
            "user_not_found",
            "User not found.",
        )

    if body.decision == "approve":
        verification.status = "approved"
        verification.approved_at = datetime.now(UTC)
        verification.failure_reason = None

        record_audit(
            db,
            action="kyc_approved",
            user_id=user_id,
        )

        email = (
            "Your identity is verified",
            "<p>Your identity has been successfully verified. You can now continue setting up your PaySplit account.</p>",
            "Your identity has been successfully verified.",
        )

    else:
        verification.status = "rejected"
        verification.failure_reason = "rejected_by_review"

        record_audit(
            db,
            action="kyc_rejected",
            user_id=user_id,
        )

        email = (
            "We couldn't verify your identity",
            "<p>We couldn't verify your identity. Please contact PaySplit support.</p>",
            "We couldn't verify your identity. Please contact PaySplit support.",
        )

    record_audit(
        db,
        action="admin_kyc_review",
        user_id=admin.user.id,
    )

    try:
        db.commit()

    except IntegrityError:
        db.rollback()

        raise AppError(
            409,
            "identity_in_use",
            "This identity is already approved on another account.",
        )

    except Exception:
        db.rollback()
        raise

    db.refresh(verification)

    safe_send_email(
        user.email,
        email[0],
        email[1],
        email[2],
    )

    return {
        "user_id": str(user_id),
        "status": verification.status,
        "decision": body.decision,
    }
