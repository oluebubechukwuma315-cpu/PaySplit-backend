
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
    if settings.app_env != "local" or settings.kyc_provider != "fake":
        raise HTTPException(status_code=404)

    provider = get_kyc_provider()

    if not isinstance(provider, FakeKycProvider):
        raise HTTPException(status_code=404)

    verification = db.scalar(
        select(KycVerification).where(
            KycVerification.user_id == current.user.id
        )
    )

    if verification is None or not verification.reference:
        raise HTTPException(
            status_code=404,
            detail="No KYC verification session found.",
        )

    if verification.status != "in_progress":
        raise HTTPException(
            status_code=409,
            detail="KYC verification is not in progress.",
        )

    if body.outcome == "passed":
        synthetic_number = str(
            current.user.id.int % 100_000_000_000
        ).zfill(11)

        result = FakeKycProvider.passed_result(
            id_number=synthetic_number,
            first_name=current.user.first_name,
            last_name=current.user.last_name,
        )
    else:
        result = FakeKycProvider.failed_result(
            failed_step="selfie"
        )

    provider.results[verification.reference] = result

    return {
        "message": "Fake KYC result configured.",
        "outcome": body.outcome,
    }
