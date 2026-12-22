from typing import Literal

from fastapi import APIRouter, BackgroundTasks, HTTPException
from pydantic import BaseModel, EmailStr
from sqlalchemy import select

from app.api.deps import CurrentUser, DbSession
from app.core.config import settings
from app.integrations.email import send_email
from app.integrations.kyc import get_kyc_provider
from app.integrations.kyc.fake import FakeKycProvider
from app.models.kyc_verification import KycVerification
from app.schemas.salary import DevPayInOut, DevPayInRequest
from app.services.dev import make_fake_pay_in

router = APIRouter(prefix="/dev", tags=["dev"])


class TestEmailRequest(BaseModel):
    to: EmailStr


class FakeKycResultRequest(BaseModel):
    outcome: Literal["passed", "failed"]


@router.post("/test-email", status_code=202)
def send_test_email(
    body: TestEmailRequest,
    background: BackgroundTasks,
):
    if settings.app_env != "local":
        raise HTTPException(status_code=404)

    background.add_task(
        send_email,
        to=body.to,
        subject="PaySplit email setup works",
        html="<p>If you can read this, email sending is wired up.</p>",
        text="If you can read this, email sending is wired up.",
    )

    return {"queued": True}


@router.post("/kyc/result")
def set_fake_kyc_result(
    body: FakeKycResultRequest,
    current: CurrentUser,
    db: DbSession,
):
    """Local only: finish the current fake session as passed or failed."""
    provider = get_kyc_provider()

    if settings.app_env != "local" or not isinstance(provider, FakeKycProvider):
        raise HTTPException(status_code=404)

    reference = db.scalar(
        select(KycVerification.reference).where(
            KycVerification.user_id == current.user.id,
            KycVerification.status == "in_progress",
        )
    )

    try:
        provider.complete(reference, body.outcome)
    except KeyError:
        raise HTTPException(
            status_code=404,
            detail="No fake KYC session in progress.",
        ) from None

    return {
        "message": "Fake KYC result configured.",
        "outcome": body.outcome,
    }


@router.post("/pay-in", response_model=DevPayInOut)
def fake_pay_in(
    body: DevPayInRequest,
    current: CurrentUser,
    db: DbSession,
):
    """Local only: pretend an employer paid your salary."""
    return make_fake_pay_in(db, current.user, body.amount)
