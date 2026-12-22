"""Where salary can go: the user's own wallets and other people's banks."""

import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    String,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql import func

from app.db.session import Base


class Wallet(Base):
    """A pot inside PaySplit. Its balance lives in the ledger."""

    __tablename__ = "wallets"

    __table_args__ = (
        CheckConstraint("target_amount > 0", name="ck_wallets_target_amount"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True,
        default=uuid.uuid4,
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id"),
        nullable=False,
        index=True,
    )

    name: Mapped[str] = mapped_column(
        String(60),
        nullable=False,
    )

    category: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
    )

    # Kobo. A goal, not a limit.
    target_amount: Mapped[int | None] = mapped_column(
        BigInteger,
        nullable=True,
    )

    description: Mapped[str | None] = mapped_column(
        String(200),
        nullable=True,
    )

    accent_color: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
    )

    # Set instead of deleting, so old transactions keep their wallet.
    archived_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )

    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )


class Beneficiary(Base):
    """Someone else's bank account."""

    __tablename__ = "beneficiaries"

    __table_args__ = (
        # The same account can be added again once it's archived.
        Index(
            "uq_beneficiaries_active_account",
            "user_id",
            "bank_code",
            "account_number",
            unique=True,
            postgresql_where=text("archived_at IS NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True,
        default=uuid.uuid4,
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id"),
        nullable=False,
        index=True,
    )

    name: Mapped[str] = mapped_column(
        String(150),
        nullable=False,
    )

    category: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
    )

    bank_code: Mapped[str] = mapped_column(
        String(10),
        nullable=False,
    )

    bank_name: Mapped[str] = mapped_column(
        String(200),
        nullable=False,
    )

    # Text, not a number: it can start with 0.
    account_number: Mapped[str] = mapped_column(
        String(10),
        nullable=False,
    )

    # What the bank says, never what the app sent.
    account_name: Mapped[str] = mapped_column(
        String(150),
        nullable=False,
    )

    narration: Mapped[str | None] = mapped_column(
        String(100),
        nullable=True,
    )

    # Paystack's name for this bank account. Must be cleared whenever the
    # account changes, or money goes to the old one.
    provider_recipient_code: Mapped[str | None] = mapped_column(
        String(50),
        nullable=True,
    )

    archived_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )

    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    @property
    def account_number_masked(self) -> str:
        return "******" + self.account_number[-4:]
