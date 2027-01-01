"""A statement of the salary account, built from the ledger.

The ledger never changes, so a statement always adds up, and the same
dates always give the same statement.
"""

from datetime import date, datetime
from typing import Literal
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.clock import LAGOS, lagos_days
from app.core.errors import AppError
from app.core.limiter import allow_statement
from app.models.ledger import LedgerAccount, LedgerEntry, LedgerJournal
from app.models.transaction import Transaction
from app.models.user import User
from app.services.documents import (
    Document,
    Statement,
    StatementLine,
    statement_csv,
    statement_pdf,
)
from app.services.ledger import SIGNED_AMOUNT
from app.services.period import check_period

# Any 12 months fit, also with a 29 February.
MAX_DAYS = 366

# What a journal did to the salary account.
LINE_NAMES = {
    ("salary_in", "post"): "Salary",
    ("wallet_allocation", "post"): "To wallet",
    ("wallet_to_salary", "post"): "From wallet",
    ("beneficiary_transfer", "post"): "Bank transfer",
    ("beneficiary_transfer", "return"): "Transfer not sent, money returned",
    ("beneficiary_transfer", "reverse"): "Transfer sent back by the bank",
}
MONEY_IN = {"salary_in", "wallet_to_salary"}


def find_salary_account(db: Session, user: User) -> UUID | None:
    """Unlike get_or_create_account, this never writes."""
    return db.scalar(
        select(LedgerAccount.id).where(
            LedgerAccount.user_id == user.id,
            LedgerAccount.kind == "salary",
        )
    )


def balance_before(db: Session, account_id: UUID | None, when: datetime) -> int:
    return int(
        db.scalar(
            select(func.coalesce(func.sum(SIGNED_AMOUNT), 0))
            .join(LedgerJournal, LedgerJournal.id == LedgerEntry.journal_id)
            .where(
                LedgerEntry.account_id == account_id,
                LedgerJournal.created_at < when,
            )
        )
    )


def build_statement(
    db: Session,
    user: User,
    first: date,
    last: date,
) -> Statement:
    start, end = lagos_days(first, last)
    account_id = find_salary_account(db, user)
    opening = balance_before(db, account_id, start)

    # One line for each journal that touched the salary account. The id
    # keeps the order fixed: a whole split has the same time.
    rows = db.execute(
        select(LedgerJournal, Transaction, func.sum(SIGNED_AMOUNT))
        .join(LedgerEntry, LedgerEntry.journal_id == LedgerJournal.id)
        .join(Transaction, Transaction.id == LedgerJournal.transaction_id)
        .where(
            LedgerEntry.account_id == account_id,
            LedgerJournal.created_at >= start,
            LedgerJournal.created_at < end,
        )
        .group_by(LedgerJournal.id, Transaction.id)
        .order_by(LedgerJournal.created_at, LedgerJournal.id)
    )

    lines = []
    balance = opening
    for journal, transaction, change in rows:
        balance += int(change)
        lines.append(
            StatementLine(
                when=journal.created_at.astimezone(LAGOS),
                reference=transaction.reference,
                type=LINE_NAMES[transaction.type, journal.kind],
                name=(
                    transaction.source_name
                    if transaction.type in MONEY_IN
                    else transaction.destination_name
                )
                or "",
                change=int(change),
                balance=balance,
            )
        )

    return Statement(
        owner=f"{user.first_name} {user.last_name}",
        first=first,
        last=last,
        opening=opening,
        closing=balance,
        lines=lines,
    )


def get_statement(
    db: Session,
    user: User,
    first: date,
    last: date,
    format_: Literal["csv", "pdf"],
) -> Document:
    check_period(first, last, max_days=MAX_DAYS)

    if not allow_statement(user.id):
        raise AppError(
            429, "rate_limited", "Too many requests. Please try again later."
        )

    statement = build_statement(db, user, first, last)
    # Making a long PDF takes a moment. Don't hold the database meanwhile.
    db.commit()

    make = statement_csv if format_ == "csv" else statement_pdf
    return make(statement)
