from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query, Response

from app.api.deps import Client, CurrentUser, DbSession, VerifiedUser
from app.schemas.common import Page
from app.schemas.split import (
    SplitDetailOut,
    SplitOut,
    SplitPreviewOut,
    SplitRunRequest,
)
from app.services import splits as split_service

router = APIRouter(prefix="/splits", tags=["splits"])


# Must come before /{split_id}, or "preview" is read as an id.
@router.get("/preview", response_model=SplitPreviewOut)
def preview_split(current: VerifiedUser, db: DbSession):
    return split_service.preview_split(db, current.user)


@router.post(
    "/run",
    response_model=SplitDetailOut,
    status_code=201,
    responses={200: {"description": "Already split. This is that split."}},
)
def run_now(
    body: SplitRunRequest,
    current: VerifiedUser,
    db: DbSession,
    client: Client,
    response: Response,
):
    split, created = split_service.run_now(
        db, current.user, body.payin_id, client
    )
    response.status_code = 201 if created else 200
    return split


@router.get("", response_model=Page[SplitOut])
def list_splits(
    current: CurrentUser,
    db: DbSession,
    page: Annotated[int, Query(ge=1, le=100_000)] = 1,
):
    return split_service.list_splits(db, current.user, page)


@router.get("/{split_id}", response_model=SplitDetailOut)
def get_split(split_id: UUID, current: CurrentUser, db: DbSession):
    return split_service.get_split(db, current.user, split_id)
