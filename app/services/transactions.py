"""The user's history. Only reads."""

from dataclasses import dataclass, field
from datetime import date
from uuid import UUID

from sqlalchemy import Select, or_, select
from sqlalchemy.orm import Session

from app.core.clock import LAGOS, lagos_days, lagos_midnight
from app.core.errors import AppError
from app.db.pagination import PAGE_SIZE, fetch_page
from app.models.split import SplitAllocation, SplitExecution
from app.models.transaction import Transaction
from app.models.transfer import Transfer
from app.models.user import User
from app.schemas.common import Page
from app.schemas.transaction import TransactionDetailOut, TransactionItemOut
from app.services.documents import Document, format_naira, receipt_pdf
from app.services.period import check_period

TYPE_NAMES = {
    "salary_in": "Salary",
    "wallet_allocation": "Allocation to wallet",
    "beneficiary_transfer": "Bank transfer",
    "wallet_to_salary": "Moved back to salary",
}


@dataclass
class TransactionFilters:
    """Everything that's set must match."""

    # wallet, beneficiary
    destination: str | None = None
    types: list[str] = field(default_factory=list)
    statuses: list[str] = field(default_factory=list)
    wallet_id: UUID | None = None
    beneficiary_id: UUID | None = None
    first_day: date | None = None
    last_day: date | None = None
    search: str = ""


def newest_first(user: User) -> Select:
    """This user's transactions.

    A whole split is saved at the same moment, so the time alone doesn't
    decide the order. The id does.
    """
    return (
        select(Transaction)
        .where(Transaction.user_id == user.id)
        .order_by(Transaction.created_at.desc(), Transaction.id.desc())
    )


def apply_filters(query: Select, filters: TransactionFilters) -> Select:
    # The wallet tab shows money into and out of wallets.
    if filters.destination == "wallet":
        query = query.where(Transaction.wallet_id.is_not(None))
    if filters.destination == "beneficiary":
        query = query.where(Transaction.beneficiary_id.is_not(None))

    if filters.types:
        query = query.where(Transaction.type.in_(filters.types))
    if filters.statuses:
        query = query.where(Transaction.status.in_(filters.statuses))
    if filters.wallet_id:
        query = query.where(Transaction.wallet_id == filters.wallet_id)
    if filters.beneficiary_id:
        query = query.where(
            Transaction.beneficiary_id == filters.beneficiary_id
        )

    if filters.first_day:
        query = query.where(
            Transaction.created_at >= lagos_midnight(filters.first_day)
        )
    if filters.last_day:
        _, end = lagos_days(filters.last_day, filters.last_day)
        query = query.where(Transaction.created_at < end)

    if filters.search:
        query = query.where(
            or_(
                Transaction.reference.icontains(
                    filters.search, autoescape=True
                ),
                Transaction.description.icontains(
                    filters.search, autoescape=True
                ),
            )
        )
    return query


def list_transactions(
    db: Session,
    user: User,
    filters: TransactionFilters,
    page: int,
) -> Page[TransactionItemOut]:
    check_period(filters.first_day, filters.last_day)

    rows, total = fetch_page(
        db, apply_filters(newest_first(user), filters), page
    )
    return Page(
        items=[TransactionItemOut.model_validate(row) for (row,) in rows],
        page=page,
        page_size=PAGE_SIZE,
        total=total,
    )


def find_transaction(
    db: Session,
    user: User,
    transaction_id: UUID,
) -> Transaction:
    transaction = db.scalar(
        select(Transaction).where(
            Transaction.id == transaction_id,
            Transaction.user_id == user.id,
        )
    )
    if transaction is None:
        raise AppError(
            404, "transaction_not_found", "Transaction not found."
        )
    return transaction


def find_split(
    db: Session,
    transaction: Transaction,
) -> tuple[UUID | None, str | None]:
    """The split it came from, or for a salary the split it started."""
    if transaction.type == "salary_in":
        return db.scalar(
            select(SplitExecution.id).where(
                SplitExecution.payin_id == transaction.id
            )
        ), None

    row = db.execute(
        select(SplitAllocation.execution_id, SplitAllocation.rule_name).where(
            SplitAllocation.transaction_id == transaction.id
        )
    ).one_or_none()
    return tuple(row) if row else (None, None)


def has_receipt(transaction: Transaction) -> bool:
    return transaction.status == "success"


def get_transaction(
    db: Session,
    user: User,
    transaction_id: UUID,
) -> TransactionDetailOut:
    transaction = find_transaction(db, user, transaction_id)
    split_id, rule_name = find_split(db, transaction)

    return TransactionDetailOut(
        **TransactionItemOut.model_validate(transaction).model_dump(),
        destination_type=transaction.destination_type,
        wallet_id=transaction.wallet_id,
        beneficiary_id=transaction.beneficiary_id,
        provider_reference=transaction.provider_reference,
        failure_reason=transaction.failure_reason,
        split_id=split_id,
        rule_name=rule_name,
        receipt_available=has_receipt(transaction),
    )


# ---------------------------------------------------------
# RECEIPT
# ---------------------------------------------------------

def name_both_sides(
    db: Session,
    user: User,
    transaction: Transaction,
) -> list[tuple[str, str]]:
    owner = f"{user.first_name} {user.last_name}"

    if transaction.type == "salary_in":
        return [
            ("From", transaction.source_name or "Employer"),
            ("To", f"{owner}, salary account"),
        ]

    if transaction.type != "beneficiary_transfer":
        return [
            ("From", transaction.source_name),
            ("To", transaction.destination_name),
        ]

    # Never read the beneficiary here. Their account may have been
    # edited since, and this money went to the old one.
    transfer = db.scalar(
        select(Transfer).where(Transfer.transaction_id == transaction.id)
    )
    lines = [("From", owner)]
    if transfer is None or transfer.account_last4 is None:
        return [*lines, ("To", transaction.destination_name)]

    return [
        *lines,
        ("To", transfer.account_name),
        ("Bank", transfer.bank_name),
        ("Account number", f"******{transfer.account_last4}"),
    ]


def get_receipt(db: Session, user: User, transaction_id: UUID) -> Document:
    transaction = find_transaction(db, user, transaction_id)

    if not has_receipt(transaction):
        raise AppError(
            409,
            "receipt_not_available",
            "Only successful transactions have a receipt.",
        )

    when = transaction.completed_at.astimezone(LAGOS)

    return receipt_pdf(
        reference=transaction.reference,
        amount=transaction.amount,
        rows=[
            ("Status", "Successful"),
            ("Type", TYPE_NAMES[transaction.type]),
            ("Date", f"{when.day} {when:%B %Y, %H:%M} (Lagos time)"),
            *name_both_sides(db, user, transaction),
            ("Fee", format_naira(transaction.fee)),
            ("Reference", transaction.reference),
        ],
    )
