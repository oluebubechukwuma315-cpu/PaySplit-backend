from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Query, Response

from app.api.deps import CurrentUser, DbSession
from app.api.files import download
from app.schemas.common import Day, Page
from app.schemas.transaction import (
    SearchText,
    TransactionDetailOut,
    TransactionItemOut,
    TransactionStatus,
    TransactionType,
)
from app.services import transactions as transaction_service
from app.services.transactions import TransactionFilters

router = APIRouter(prefix="/transactions", tags=["transactions"])


@router.get("", response_model=Page[TransactionItemOut])
def list_transactions(
    current: CurrentUser,
    db: DbSession,
    destination: Literal["wallet", "beneficiary"] | None = None,
    types: Annotated[
        list[TransactionType] | None, Query(alias="type")
    ] = None,
    statuses: Annotated[
        list[TransactionStatus] | None, Query(alias="status")
    ] = None,
    wallet_id: UUID | None = None,
    beneficiary_id: UUID | None = None,
    first: Annotated[Day | None, Query(alias="from")] = None,
    last: Annotated[Day | None, Query(alias="to")] = None,
    q: Annotated[SearchText, Query(max_length=100)] = "",
    page: Annotated[int, Query(ge=1, le=100_000)] = 1,
):
    filters = TransactionFilters(
        destination=destination,
        types=types or [],
        statuses=statuses or [],
        wallet_id=wallet_id,
        beneficiary_id=beneficiary_id,
        first_day=first,
        last_day=last,
        search=q,
    )
    return transaction_service.list_transactions(
        db, current.user, filters, page
    )


@router.get("/{transaction_id}", response_model=TransactionDetailOut)
def get_transaction(
    transaction_id: UUID,
    current: CurrentUser,
    db: DbSession,
):
    return transaction_service.get_transaction(
        db, current.user, transaction_id
    )


@router.get(
    "/{transaction_id}/receipt",
    response_class=Response,
    responses={200: {"content": {"application/pdf": {}}}},
)
def get_receipt(
    transaction_id: UUID,
    current: CurrentUser,
    db: DbSession,
):
    return download(
        transaction_service.get_receipt(db, current.user, transaction_id)
    )
