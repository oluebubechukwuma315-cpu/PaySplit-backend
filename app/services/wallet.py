from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.client import ClientInfo
from app.core.errors import AppError
from app.models.destination import Wallet
from app.models.transaction import Transaction
from app.models.user import User
from app.schemas.wallet import (
    WalletCreateRequest,
    WalletDetailOut,
    WalletOut,
    WalletUpdateRequest,
)
from app.services.audit import audit
from app.services.ledger import (
    InsufficientFunds,
    get_or_create_account,
    get_wallet_balances,
    new_reference,
    post_journal,
)
from app.services.split_rule import (
    build_brief,
    find_rule_of,
    refuse_if_ruled,
)

# ---------------------------------------------------------
# HELPERS
# ---------------------------------------------------------

def find_wallet(
    db: Session,
    user: User,
    wallet_id: UUID,
    lock: bool = False,
) -> Wallet:
    """This user's wallet, or 404. Archived ones count as gone."""
    query = select(Wallet).where(
        Wallet.id == wallet_id,
        Wallet.user_id == user.id,
        Wallet.archived_at.is_(None),
    )
    if lock:
        query = query.with_for_update()

    wallet = db.scalar(query)
    if wallet is None:
        raise AppError(404, "wallet_not_found", "Wallet not found.")

    return wallet


def progress_percent(balance: int, target_amount: int | None) -> int | None:
    if target_amount is None:
        return None
    return min(100, balance * 100 // target_amount)


def build_wallet(wallet: Wallet, balance: int) -> WalletOut:
    return WalletOut(
        id=wallet.id,
        name=wallet.name,
        category=wallet.category,
        accent_color=wallet.accent_color,
        description=wallet.description,
        balance=balance,
        target_amount=wallet.target_amount,
        progress_percent=progress_percent(balance, wallet.target_amount),
        created_at=wallet.created_at,
    )


def build_wallet_detail(db: Session, wallet: Wallet) -> WalletDetailOut:
    totals = dict(
        db.execute(
            select(Transaction.type, func.sum(Transaction.amount))
            .where(
                Transaction.wallet_id == wallet.id,
                Transaction.status == "success",
            )
            .group_by(Transaction.type)
        ).all()
    )
    balance = get_wallet_balances(db, wallet.user_id).get(wallet.id, 0)
    rule = find_rule_of(db, wallet)

    return WalletDetailOut(
        **build_wallet(wallet, balance).model_dump(),
        total_allocated=int(totals.get("wallet_allocation", 0)),
        total_moved_back=int(totals.get("wallet_to_salary", 0)),
        rule=build_brief(rule) if rule else None,
    )


# ---------------------------------------------------------
# CREATE, READ, EDIT, ARCHIVE
# ---------------------------------------------------------

def create_wallet(
    db: Session,
    user: User,
    data: WalletCreateRequest,
    client: ClientInfo,
) -> WalletDetailOut:
    wallet = Wallet(user_id=user.id, **data.model_dump())
    db.add(wallet)
    db.flush()

    get_or_create_account(db, "wallet", user.id, wallet.id)
    audit(db, "wallet_created", user, client)
    db.commit()

    return build_wallet_detail(db, wallet)


def list_wallets(db: Session, user: User) -> list[WalletOut]:
    wallets = db.scalars(
        select(Wallet)
        .where(Wallet.user_id == user.id, Wallet.archived_at.is_(None))
        .order_by(Wallet.created_at, Wallet.id)
    ).all()
    balances = get_wallet_balances(db, user.id)

    return [
        build_wallet(wallet, balances.get(wallet.id, 0)) for wallet in wallets
    ]


def get_wallet(db: Session, user: User, wallet_id: UUID) -> WalletDetailOut:
    return build_wallet_detail(db, find_wallet(db, user, wallet_id))


def update_wallet(
    db: Session,
    user: User,
    wallet_id: UUID,
    data: WalletUpdateRequest,
    client: ClientInfo,
) -> WalletDetailOut:
    wallet = find_wallet(db, user, wallet_id, lock=True)

    for field, value in data.model_dump(exclude_unset=True).items():
        setattr(wallet, field, value)

    audit(db, "wallet_updated", user, client)
    db.commit()

    return build_wallet_detail(db, wallet)


def archive_wallet(
    db: Session,
    user: User,
    wallet_id: UUID,
    client: ClientInfo,
) -> None:
    # Money can't arrive while we check: every transaction for this
    # wallet has to wait for the lock on its row.
    wallet = find_wallet(db, user, wallet_id, lock=True)

    refuse_if_ruled(db, wallet)

    if get_wallet_balances(db, user.id).get(wallet.id, 0) != 0:
        raise AppError(
            409,
            "wallet_not_empty",
            "Move the money back to your salary account first.",
        )

    wallet.archived_at = datetime.now(UTC)
    audit(db, "wallet_archived", user, client)
    db.commit()


# ---------------------------------------------------------
# MOVE MONEY BACK TO SALARY
# ---------------------------------------------------------

def check_idempotency_key(key: str | None) -> str:
    key = (key or "").strip()

    if not 0 < len(key) <= 64:
        raise AppError(
            422,
            "idempotency_key_required",
            "Send an Idempotency-Key header of 1 to 64 characters.",
        )

    return key


def find_earlier_move(
    db: Session,
    user: User,
    key: str,
    wallet_id: UUID,
    amount: int,
) -> Transaction | None:
    """What this key did before. A key can only ever mean one move."""
    earlier = db.scalar(
        select(Transaction).where(
            Transaction.user_id == user.id,
            Transaction.idempotency_key == key,
        )
    )

    if earlier is not None and (
        earlier.type != "wallet_to_salary"
        or earlier.wallet_id != wallet_id
        or earlier.amount != amount
    ):
        raise AppError(
            409,
            "idempotency_key_reused",
            "This Idempotency-Key was already used for something else.",
        )

    return earlier


def move_to_salary(
    db: Session,
    user: User,
    wallet_id: UUID,
    amount: int,
    idempotency_key: str | None,
    client: ClientInfo,
) -> Transaction:
    """Only our ledger changes. The money never leaves PaySplit."""
    key = check_idempotency_key(idempotency_key)
    wallet = find_wallet(db, user, wallet_id)

    earlier = find_earlier_move(db, user, key, wallet_id, amount)
    if earlier is not None:
        return earlier

    transaction = Transaction(
        user_id=user.id,
        reference=new_reference(),
        type="wallet_to_salary",
        status="success",
        amount=amount,
        description=f"Moved from {wallet.name}",
        category=wallet.category,
        source_name=wallet.name,
        destination_name="Salary account",
        wallet_id=wallet.id,
        idempotency_key=key,
        completed_at=datetime.now(UTC),
    )
    db.add(transaction)

    try:
        db.flush()
    except IntegrityError:
        # The same request arrived twice at once, and the other one won.
        db.rollback()
        earlier = find_earlier_move(db, user, key, wallet_id, amount)
        if earlier is None:
            raise
        return earlier

    try:
        post_journal(
            db,
            transaction,
            "post",
            [
                (
                    get_or_create_account(db, "wallet", user.id, wallet.id),
                    "debit",
                    amount,
                ),
                (
                    get_or_create_account(db, "salary", user.id),
                    "credit",
                    amount,
                ),
            ],
        )
    except InsufficientFunds:
        db.rollback()
        raise AppError(
            409,
            "insufficient_funds",
            "This wallet doesn't have enough money.",
        ) from None

    audit(db, "wallet_moved_to_salary", user, client)
    db.commit()

    return transaction
