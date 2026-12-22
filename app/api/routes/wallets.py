from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Header

from app.api.deps import Client, CurrentUser, DbSession, VerifiedUser
from app.schemas.transaction import TransactionOut
from app.schemas.wallet import (
    MoveRequest,
    WalletCreateRequest,
    WalletDetailOut,
    WalletOut,
    WalletUpdateRequest,
)
from app.services import wallet as wallet_service

router = APIRouter(prefix="/wallets", tags=["wallets"])


@router.post("", response_model=WalletDetailOut, status_code=201)
def create_wallet(
    body: WalletCreateRequest,
    current: CurrentUser,
    db: DbSession,
    client: Client,
):
    return wallet_service.create_wallet(db, current.user, body, client)


@router.get("", response_model=list[WalletOut])
def list_wallets(current: CurrentUser, db: DbSession):
    return wallet_service.list_wallets(db, current.user)


@router.get("/{wallet_id}", response_model=WalletDetailOut)
def get_wallet(wallet_id: UUID, current: CurrentUser, db: DbSession):
    return wallet_service.get_wallet(db, current.user, wallet_id)


@router.patch("/{wallet_id}", response_model=WalletDetailOut)
def update_wallet(
    wallet_id: UUID,
    body: WalletUpdateRequest,
    current: CurrentUser,
    db: DbSession,
    client: Client,
):
    return wallet_service.update_wallet(
        db, current.user, wallet_id, body, client
    )


@router.delete("/{wallet_id}", status_code=204)
def delete_wallet(
    wallet_id: UUID,
    current: CurrentUser,
    db: DbSession,
    client: Client,
):
    wallet_service.archive_wallet(db, current.user, wallet_id, client)


@router.post(
    "/{wallet_id}/move",
    response_model=TransactionOut,
    status_code=201,
)
def move_to_salary(
    wallet_id: UUID,
    body: MoveRequest,
    current: VerifiedUser,
    db: DbSession,
    client: Client,
    idempotency_key: Annotated[str | None, Header()] = None,
):
    return wallet_service.move_to_salary(
        db,
        current.user,
        wallet_id,
        body.amount,
        idempotency_key,
        client,
    )
