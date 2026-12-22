import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    String,
    UniqueConstraint,
    event,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql import func

from app.db.session import Base


class LedgerAccount(Base):
    """One pot of money. Its balance is the sum of its entries."""

    __tablename__ = "ledger_accounts"

    __table_args__ = (
        # Users own salary and wallet accounts. PaySplit owns the rest.
        CheckConstraint(
            "(kind = 'salary' AND user_id IS NOT NULL AND wallet_id IS NULL)"
            " OR (kind = 'wallet' AND user_id IS NOT NULL"
            " AND wallet_id IS NOT NULL)"
            " OR (kind IN ('payouts_in_transit', 'provider_balance',"
            " 'provider_fees') AND user_id IS NULL AND wallet_id IS NULL)",
            name="ck_ledger_accounts_owner",
        ),
        # One salary account per user, one account per wallet,
        # one of each system account.
        Index(
            "uq_ledger_salary_user",
            "user_id",
            unique=True,
            postgresql_where=text("kind = 'salary'"),
        ),
        Index(
            "uq_ledger_wallet",
            "wallet_id",
            unique=True,
            postgresql_where=text("kind = 'wallet'"),
        ),
        Index(
            "uq_ledger_system_kind",
            "kind",
            unique=True,
            postgresql_where=text("user_id IS NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True,
        default=uuid.uuid4,
    )

    kind: Mapped[str] = mapped_column(
        String(30),
        nullable=False,
    )

    user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id"),
        nullable=True,
        index=True,
    )

    # The foreign key arrives with the wallets table.
    wallet_id: Mapped[uuid.UUID | None] = mapped_column(
        nullable=True,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )


class LedgerJournal(Base):
    """A group of entries that belong together and always balance."""

    __tablename__ = "ledger_journals"

    __table_args__ = (
        # The same step of a transaction can never be posted twice.
        UniqueConstraint(
            "transaction_id",
            "kind",
            name="uq_ledger_journals_transaction_kind",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True,
        default=uuid.uuid4,
    )

    transaction_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("transactions.id"),
        nullable=False,
    )

    # post, settle, return, reverse
    kind: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )


class LedgerEntry(Base):
    """One side of a movement."""

    __tablename__ = "ledger_entries"

    __table_args__ = (
        CheckConstraint("amount > 0", name="ck_ledger_entries_amount"),
        CheckConstraint(
            "direction IN ('debit', 'credit')",
            name="ck_ledger_entries_direction",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True,
        default=uuid.uuid4,
    )

    journal_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("ledger_journals.id"),
        nullable=False,
        index=True,
    )

    account_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("ledger_accounts.id"),
        nullable=False,
        index=True,
    )

    direction: Mapped[str] = mapped_column(
        String(6),
        nullable=False,
    )

    # Kobo.
    amount: Mapped[int] = mapped_column(
        BigInteger,
        nullable=False,
    )


def _refuse_change(mapper, connection, target):
    raise RuntimeError(
        "Ledger rows can't be changed or deleted. Post an opposite journal."
    )


for _model in (LedgerJournal, LedgerEntry):
    event.listen(_model, "before_update", _refuse_change)
    event.listen(_model, "before_delete", _refuse_change)
