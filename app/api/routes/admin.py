from fastapi import APIRouter

from app.api.deps import AdminUser

router = APIRouter(prefix="/admin", tags=["Admin"])


@router.get("/dashboard")
def admin_dashboard(admin: AdminUser):
    return {
        "message": "Welcome to the admin dashboard",
        "admin_id": str(admin.user.id),
    }