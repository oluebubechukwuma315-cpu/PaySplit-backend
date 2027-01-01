from uuid import UUID

from fastapi import APIRouter, Response

from app.api.deps import CurrentUser, DbSession
from app.api.files import download
from app.api.filters import PageNumber, TransactionQuery
from app.schemas.common import Page
from app.schemas.transaction import (
    TransactionDetailOut,
    TransactionItemOut,
)
from app.services import transactions as transaction_service

router = APIRouter(prefix="/transactions", tags=["transactions"])


@router.get("", response_model=Page[TransactionItemOut])
def list_transactions(
    current: CurrentUser,
    db: DbSession,
    filters: TransactionQuery,
    page: PageNumber = 1,
):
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
