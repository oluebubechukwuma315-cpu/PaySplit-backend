import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql import func

from app.db.session import Base


class SplitRule(Base):
    """An instruction: send this much of my salary to that place."""

    __tablename__ = "split_rules"

    __table_args__ = (
        CheckConstraint(
            "(destination_type = 'wallet' AND wallet_id IS NOT NULL"
            " AND beneficiary_id IS NULL)"
            " OR (destination_type = 'beneficiary'"
            " AND beneficiary_id IS NOT NULL AND wallet_id IS NULL)",
            name="ck_split_rules_destination",
        ),
        # IS NOT NULL matters: Postgres lets a check pass when its answer
        # is "unknown", and NULL > 0 is unknown.
        CheckConstraint(
            "(method = 'fixed' AND amount IS NOT NULL AND amount > 0"
            " AND percentage_bp IS NULL)"
            " OR (method = 'percentage' AND percentage_bp IS NOT NULL"
            " AND percentage_bp BETWEEN 1 AND 10000 AND amount IS NULL)",
            name="ck_split_rules_how_much",
        ),
        CheckConstraint(
            "priority BETWEEN 1 AND 10",
            name="ck_split_rules_priority",
        ),
        CheckConstraint(
            "status IN ('draft', 'active', 'paused')",
            name="ck_split_rules_status",
        ),
        Index("ix_split_rules_user_status", "user_id", "status"),
        # One rule for each wallet and each beneficiary.
        Index(
            "uq_split_rules_wallet",
            "wallet_id",
            unique=True,
            postgresql_where=text("deleted_at IS NULL"),
        ),
        Index(
            "uq_split_rules_beneficiary",
            "beneficiary_id",
            unique=True,
            postgresql_where=text("deleted_at IS NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True,
        default=uuid.uuid4,
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id"),
        nullable=False,
    )

    name: Mapped[str] = mapped_column(
        String(80),
        nullable=False,
    )

    # wallet, beneficiary
    destination_type: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
    )

    wallet_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("wallets.id"),
        nullable=True,
    )

    beneficiary_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("beneficiaries.id"),
        nullable=True,
    )

    # fixed, percentage
    method: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
    )

    # Kobo.
    amount: Mapped[int | None] = mapped_column(
        BigInteger,
        nullable=True,
    )

    # Hundredths of a percent: 12.5% is 1250.
    percentage_bp: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True,
    )

    # 1 runs first, 10 runs last.
    priority: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
    )

    # draft, active, paused
    status: Mapped[str] = mapped_column(
        String(20),
        default="draft",
        nullable=False,
    )

    activated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    # Set instead of deleting, so old splits keep their rule.
    deleted_at: Mapped[datetime | None] = mapped_column(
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
