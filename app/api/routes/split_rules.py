from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query

from app.api.deps import Client, CurrentUser, DbSession, VerifiedUser
from app.schemas.common import CleanText, Page
from app.schemas.split_rule import (
    RuleStatus,
    SplitRuleCreateRequest,
    SplitRuleOut,
    SplitRuleSummaryOut,
    SplitRuleUpdateRequest,
)
from app.services import split_rule as split_rule_service

router = APIRouter(prefix="/split-rules", tags=["split rules"])


@router.post("", response_model=SplitRuleOut, status_code=201)
def create_rule(
    body: SplitRuleCreateRequest,
    current: CurrentUser,
    db: DbSession,
    client: Client,
):
    return split_rule_service.create_rule(db, current.user, body, client)


@router.get("", response_model=Page[SplitRuleOut])
def list_rules(
    current: CurrentUser,
    db: DbSession,
    status: RuleStatus | None = None,
    q: Annotated[CleanText, Query(max_length=100)] = "",
    page: Annotated[int, Query(ge=1, le=100_000)] = 1,
):
    return split_rule_service.list_rules(db, current.user, status, q, page)


# Must come before /{rule_id}, or "summary" is read as an id.
@router.get("/summary", response_model=SplitRuleSummaryOut)
def get_summary(current: CurrentUser, db: DbSession):
    return split_rule_service.get_summary(db, current.user)


@router.get("/{rule_id}", response_model=SplitRuleOut)
def get_rule(rule_id: UUID, current: CurrentUser, db: DbSession):
    return split_rule_service.get_rule(db, current.user, rule_id)


@router.patch("/{rule_id}", response_model=SplitRuleOut)
def update_rule(
    rule_id: UUID,
    body: SplitRuleUpdateRequest,
    current: CurrentUser,
    db: DbSession,
    client: Client,
):
    return split_rule_service.update_rule(
        db, current.user, rule_id, body, client
    )


@router.delete("/{rule_id}", status_code=204)
def delete_rule(
    rule_id: UUID,
    current: CurrentUser,
    db: DbSession,
    client: Client,
):
    split_rule_service.delete_rule(db, current.user, rule_id, client)


@router.post("/{rule_id}/activate", response_model=SplitRuleOut)
def activate_rule(
    rule_id: UUID,
    current: VerifiedUser,
    db: DbSession,
    client: Client,
):
    return split_rule_service.activate_rule(
        db, current.user, rule_id, client
    )


@router.post("/{rule_id}/pause", response_model=SplitRuleOut)
def pause_rule(
    rule_id: UUID,
    current: CurrentUser,
    db: DbSession,
    client: Client,
):
    return split_rule_service.pause_rule(db, current.user, rule_id, client)


@router.post("/{rule_id}/resume", response_model=SplitRuleOut)
def resume_rule(
    rule_id: UUID,
    current: VerifiedUser,
    db: DbSession,
    client: Client,
):
    return split_rule_service.resume_rule(db, current.user, rule_id, client)
