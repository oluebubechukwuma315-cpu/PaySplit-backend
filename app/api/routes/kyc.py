
from fastapi import APIRouter, Request

from app.api.deps import CurrentUser, DbSession
from app.core.limiter import limiter
from app.services.kyc import (
    get_kyc_status,
    start_kyc_session,
    verify_kyc,
)

router = APIRouter(prefix="/kyc", tags=["kyc"])


@router.get("")
def get_status(
    current: CurrentUser,
    db: DbSession,
):
    return get_kyc_status(db, current.user)


@router.post("/session")
@limiter.limit("10/hour")
def create_session(
    request: Request,
    current: CurrentUser,
    db: DbSession,
):
    return start_kyc_session(db, current.user)


@router.post("/verify")
@limiter.limit("30/hour")
def verify_identity(
    request: Request,
    current: CurrentUser,
    db: DbSession,
):
    return verify_kyc(db, current.user)
