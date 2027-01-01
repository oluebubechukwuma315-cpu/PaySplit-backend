from fastapi import APIRouter, Request

from app.api.deps import Client, CurrentUser, DbSession
from app.schemas.profile import (
    NameUpdateRequest,
    ProfileOut,
    ProfileUpdateRequest,
)
from app.services.profile import update_name, update_profile

router = APIRouter(prefix="/profile", tags=["profile"])


@router.get("", response_model=ProfileOut)
def get_profile(current: CurrentUser):
    return current.user


@router.put("", response_model=ProfileOut)
def put_profile(
    request: Request,
    body: ProfileUpdateRequest,
    current: CurrentUser,
    db: DbSession,
):
    return update_profile(
        db,
        current.user,
        body,
        ip=request.client.host if request.client else None,
        user_agent=request.headers.get("user-agent"),
    )


@router.patch("", response_model=ProfileOut)
def patch_name(
    body: NameUpdateRequest,
    current: CurrentUser,
    db: DbSession,
    client: Client,
):
    return update_name(db, current.user, body, client)
