"""The ledger: every movement of money, written as balanced journals.

Nothing here commits. The caller commits, so a transaction, its entries
and whatever caused them are saved together or not at all.
"""

import secrets
from collections import Counter
from uuid import UUID

from sqlalchemy import case, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.clock import lagos_now
from app.models.ledger import LedgerAccount, LedgerEntry, LedgerJournal
from app.models.transaction import Transaction
from app.models.user import User
from app.schemas.ledger import BalancesOut

# Accounts where a debit makes the balance go up.
DEBIT_NORMAL = {"provider_balance", "provider_fees"}

# Credits count up, debits count down.
SIGNED_AMOUNT = case(
    (LedgerEntry.direction == "credit", LedgerEntry.amount),
    else_=-LedgerEntry.amount,
)


class InsufficientFunds(Exception):
    """An account doesn't hold enough for this movement."""


def new_reference() -> str:
    """For example pay-20261125-4f9a1c07be32. Paystack needs lowercase."""
    today = lagos_now().strftime("%Y%m%d")
    return f"pay-{today}-{secrets.token_hex(6)}"


def get_or_create_account(
    db: Session,
    kind: str,
    user_id: UUID | None = None,
    wallet_id: UUID | None = None,
) -> LedgerAccount:
    query = select(LedgerAccount).where(
        LedgerAccount.kind == kind,
        LedgerAccount.user_id == user_id,
        LedgerAccount.wallet_id == wallet_id,
    )

    account = db.scalar(query)
    if account is not None:
        return account

    try:
        with db.begin_nested():
            account = LedgerAccount(
                kind=kind,
                user_id=user_id,
                wallet_id=wallet_id,
            )
            db.add(account)
    except IntegrityError:
        # Another request made it first. Anything else is a real error.
        account = db.scalar(query)
        if account is None:
            raise

    return account


def get_balance(db: Session, account: LedgerAccount) -> int:
    total = db.scalar(
        select(func.coalesce(func.sum(SIGNED_AMOUNT), 0)).where(
            LedgerEntry.account_id == account.id
        )
    )
    return int(-total if account.kind in DEBIT_NORMAL else total)


def post_journal(
    db: Session,
    transaction: Transaction,
    kind: str,
    lines: list[tuple[LedgerAccount, str, int]],
) -> LedgerJournal:
    """Add one balanced journal. The caller commits."""
    if any(side not in ("debit", "credit") for _, side, _ in lines):
        raise ValueError("Each line must be a debit or a credit.")

    debits = sum(amount for _, side, amount in lines if side == "debit")
    credits = sum(amount for _, side, amount in lines if side == "credit")

    if debits != credits or debits <= 0 or any(a <= 0 for *_, a in lines):
        raise ValueError("Journal does not balance.")

    # Lock the user's accounts so two requests can't both spend the
    # same money. Always salary before wallet ("salary" sorts first),
    # so a split and a wallet move can't block each other forever.
    user_accounts = {
        account.id: account
        for account, *_ in lines
        if account.user_id is not None
    }
    if user_accounts:
        db.scalars(
            select(LedgerAccount)
            .where(LedgerAccount.id.in_(user_accounts))
            .order_by(LedgerAccount.kind, LedgerAccount.id)
            .with_for_update()
        ).all()

    # Add up per account: two debits must not each pass on their own.
    spending = Counter()
    for account, side, amount in lines:
        if side == "debit" and account.id in user_accounts:
            spending[account.id] += amount

    for account_id, amount in spending.items():
        account = user_accounts[account_id]
        if get_balance(db, account) < amount:
            raise InsufficientFunds(account.kind)

    journal = LedgerJournal(transaction_id=transaction.id, kind=kind)
    db.add(journal)
    db.flush()

    db.add_all(
        LedgerEntry(
            journal_id=journal.id,
            account_id=account.id,
            direction=side,
            amount=amount,
        )
        for account, side, amount in lines
    )
    db.flush()

    return journal


def get_wallet_balances(db: Session, user_id: UUID) -> dict[UUID, int]:
    """Every wallet of this user, in one query."""
    rows = db.execute(
        select(LedgerAccount.wallet_id, func.sum(SIGNED_AMOUNT))
        .join(LedgerEntry, LedgerEntry.account_id == LedgerAccount.id)
        .where(
            LedgerAccount.user_id == user_id,
            LedgerAccount.kind == "wallet",
        )
        .group_by(LedgerAccount.wallet_id)
    )
    return {wallet_id: int(total) for wallet_id, total in rows}


def get_user_balances(db: Session, user: User) -> BalancesOut:
    by_kind = dict(
        db.execute(
            select(LedgerAccount.kind, func.sum(SIGNED_AMOUNT))
            .join(LedgerEntry, LedgerEntry.account_id == LedgerAccount.id)
            .where(LedgerAccount.user_id == user.id)
            .group_by(LedgerAccount.kind)
        ).all()
    )

    in_transit = db.scalar(
        select(func.coalesce(func.sum(Transaction.amount), 0)).where(
            Transaction.user_id == user.id,
            Transaction.type == "beneficiary_transfer",
            Transaction.status.in_(["pending", "retrying"]),
        )
    )

    return BalancesOut(
        currency="NGN",
        salary=int(by_kind.get("salary", 0)),
        wallets_total=int(by_kind.get("wallet", 0)),
        in_transit=int(in_transit),
    )


def check_ledger(db: Session) -> list[str]:
    """Look for mistakes. An empty list means the ledger is healthy."""
    problems = []

    unbalanced = db.scalars(
        select(LedgerJournal.id)
        .outerjoin(LedgerEntry, LedgerEntry.journal_id == LedgerJournal.id)
        .group_by(LedgerJournal.id)
        .having(
            (func.count(LedgerEntry.id) == 0)
            | (func.sum(SIGNED_AMOUNT) != 0)
        )
    ).all()
    problems += [f"Journal {id_} doesn't balance." for id_ in unbalanced]

    totals = dict(
        db.execute(
            select(LedgerAccount.kind, func.sum(SIGNED_AMOUNT))
            .join(LedgerEntry, LedgerEntry.account_id == LedgerAccount.id)
            .group_by(LedgerAccount.kind)
        ).all()
    )
    held = -sum(totals.get(kind, 0) for kind in DEBIT_NORMAL)
    owed = sum(
        total for kind, total in totals.items() if kind not in DEBIT_NORMAL
    )
    if held != owed:
        problems.append(f"We hold {held} (with fees) but owe {owed}.")

    return problems
