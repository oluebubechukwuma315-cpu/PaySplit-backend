from uuid import UUID

from fastapi import APIRouter

from app.api.deps import AdminUser, DbSession
from app.schemas.kyc import KycReviewRequest, KycStatusOut
from app.services.kyc import review_kyc

router = APIRouter(prefix="/admin", tags=["Admin"])


@router.get("/dashboard")
def admin_dashboard(admin: AdminUser):
    return {
        "message": "Welcome to the admin dashboard",
        "admin_id": str(admin.user.id),
    }


@router.post("/kyc/{user_id}/review", response_model=KycStatusOut)
def review_kyc_route(
    user_id: UUID,
    body: KycReviewRequest,
    admin: AdminUser,
    db: DbSession,
):
    return review_kyc(db, admin.user, user_id, body.decision)
