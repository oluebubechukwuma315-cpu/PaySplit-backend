import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql import func

from app.db.session import Base


class Transaction(Base):
    """One movement of money, as the user sees it in their history."""

    __tablename__ = "transactions"

    __table_args__ = (
        CheckConstraint("amount > 0", name="ck_transactions_amount"),
        CheckConstraint("fee >= 0", name="ck_transactions_fee"),
        UniqueConstraint(
            "user_id",
            "idempotency_key",
            name="uq_transactions_user_idempotency_key",
        ),
        Index("ix_transactions_user_created", "user_id", "created_at"),
        # The same provider payment can only be recorded once.
        Index(
            "uq_transactions_salary_provider_reference",
            "provider_reference",
            unique=True,
            postgresql_where=text("type = 'salary_in'"),
        ),
        # Almost always empty, so the worker's search stays fast.
        Index(
            "ix_transactions_auto_split_due",
            "created_at",
            postgresql_where=text("auto_split_due"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True,
        default=uuid.uuid4,
    )

    # No cascade: financial history must outlive everything else.
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id"),
        nullable=False,
    )

    reference: Mapped[str] = mapped_column(
        String(40),
        unique=True,
        nullable=False,
    )

    # salary_in, wallet_allocation, beneficiary_transfer, wallet_to_salary
    type: Mapped[str] = mapped_column(
        String(30),
        nullable=False,
    )

    # pending, retrying, success, failed, reversed
    status: Mapped[str] = mapped_column(
        String(20),
        default="pending",
        nullable=False,
    )

    # Kobo.
    amount: Mapped[int] = mapped_column(
        BigInteger,
        nullable=False,
    )

    fee: Mapped[int] = mapped_column(
        BigInteger,
        default=0,
        nullable=False,
    )

    currency: Mapped[str] = mapped_column(
        String(3),
        default="NGN",
        nullable=False,
    )

    # The wallet or beneficiary this moved money to or from, if any.
    wallet_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("wallets.id"),
        nullable=True,
        index=True,
    )

    beneficiary_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("beneficiaries.id"),
        nullable=True,
        index=True,
    )

    # Copied in when the row is created, so old rows survive a rename.
    description: Mapped[str | None] = mapped_column(
        String(200),
        nullable=True,
    )

    category: Mapped[str | None] = mapped_column(
        String(20),
        nullable=True,
    )

    source_name: Mapped[str | None] = mapped_column(
        String(150),
        nullable=True,
    )

    destination_name: Mapped[str | None] = mapped_column(
        String(150),
        nullable=True,
    )

    provider_reference: Mapped[str | None] = mapped_column(
        String(100),
        nullable=True,
    )

    idempotency_key: Mapped[str | None] = mapped_column(
        String(64),
        nullable=True,
    )

    failure_reason: Mapped[str | None] = mapped_column(
        String(100),
        nullable=True,
    )

    # A salary that should be split without the user asking.
    auto_split_due: Mapped[bool] = mapped_column(
        Boolean,
        default=False,
        server_default=text("false"),
        nullable=False,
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

    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    @property
    def direction(self) -> str:
        """in, out, or internal when the money stays inside PaySplit."""
        return {"salary_in": "in", "beneficiary_transfer": "out"}.get(
            self.type, "internal"
        )

    @property
    def destination_type(self) -> str:
        return {
            "wallet_allocation": "wallet",
            "beneficiary_transfer": "beneficiary",
        }.get(self.type, "salary")
