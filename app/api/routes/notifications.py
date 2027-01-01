from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query

from app.api.deps import Client, CurrentUser, DbSession
from app.schemas.notification import (
    NotificationPage,
    PreferencesOut,
    PreferencesRequest,
)
from app.services import notification_preferences as preference_service
from app.services import notifications as notification_service

router = APIRouter(tags=["notifications"])


@router.get("/notifications", response_model=NotificationPage)
def list_notifications(
    current: CurrentUser,
    db: DbSession,
    unread: bool = False,
    page: Annotated[int, Query(ge=1, le=100_000)] = 1,
):
    return notification_service.list_notifications(
        db, current.user, unread, page
    )


@router.post("/notifications/read-all", status_code=204)
def mark_all_read(current: CurrentUser, db: DbSession):
    notification_service.mark_all_read(db, current.user)


@router.post("/notifications/{notification_id}/read", status_code=204)
def mark_read(
    notification_id: UUID,
    current: CurrentUser,
    db: DbSession,
):
    notification_service.mark_read(db, current.user, notification_id)


@router.get("/notification-preferences", response_model=PreferencesOut)
def get_preferences(current: CurrentUser, db: DbSession):
    return preference_service.get_preferences(db, current.user)


@router.put("/notification-preferences", response_model=PreferencesOut)
def save_preferences(
    body: PreferencesRequest,
    current: CurrentUser,
    db: DbSession,
    client: Client,
):
    return preference_service.save_preferences(
        db, current.user, body, client
    )
