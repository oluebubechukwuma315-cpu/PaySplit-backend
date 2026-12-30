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
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql import func

from app.db.session import Base


class SplitExecution(Base):
    """One salary payment, divided by the user's rules."""

    __tablename__ = "split_executions"

    __table_args__ = (
        CheckConstraint(
            "trigger IN ('auto', 'manual')",
            name="ck_split_executions_trigger",
        ),
        CheckConstraint(
            "status IN ('pending', 'successful',"
            " 'partially_completed', 'failed')",
            name="ck_split_executions_status",
        ),
        Index("ix_split_executions_user_created", "user_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True,
        default=uuid.uuid4,
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id"),
        nullable=False,
    )

    # Unique: the database itself refuses to split a salary twice.
    payin_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("transactions.id"),
        unique=True,
        nullable=False,
    )

    # auto, manual
    trigger: Mapped[str] = mapped_column(
        String(10),
        nullable=False,
    )

    # pending, successful, partially_completed, failed
    status: Mapped[str] = mapped_column(
        String(25),
        default="pending",
        nullable=False,
    )

    # Kobo. The payment being split.
    salary_amount: Mapped[int] = mapped_column(
        BigInteger,
        nullable=False,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )

    # Empty while pending.
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )


class SplitAllocation(Base):
    """What one rule did in one split, even if it was skipped."""

    __tablename__ = "split_allocations"

    __table_args__ = (
        UniqueConstraint(
            "execution_id",
            "rule_id",
            name="uq_split_allocations_execution_rule",
        ),
        CheckConstraint(
            "status IN ('success', 'pending', 'failed', 'skipped')",
            name="ck_split_allocations_status",
        ),
        CheckConstraint(
            "requested_amount >= 0 AND available_amount >= 0"
            " AND actual_amount BETWEEN 0 AND requested_amount",
            name="ck_split_allocations_amounts",
        ),
        # Skipped means no money moved, and nothing else does.
        CheckConstraint(
            "(status = 'skipped') = (transaction_id IS NULL)",
            name="ck_split_allocations_transaction",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True,
        default=uuid.uuid4,
    )

    execution_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("split_executions.id"),
        nullable=False,
    )

    rule_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("split_rules.id"),
        nullable=False,
        index=True,
    )

    # Copies of the rule, so history doesn't change when the rule does.
    rule_name: Mapped[str] = mapped_column(
        String(80),
        nullable=False,
    )

    destination_type: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
    )

    destination_name: Mapped[str] = mapped_column(
        String(150),
        nullable=False,
    )

    method: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
    )

    amount: Mapped[int | None] = mapped_column(
        BigInteger,
        nullable=True,
    )

    percentage_bp: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True,
    )

    priority: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
    )

    # Kobo. What the rule wanted, and what was left when its turn came.
    requested_amount: Mapped[int] = mapped_column(
        BigInteger,
        nullable=False,
    )

    available_amount: Mapped[int] = mapped_column(
        BigInteger,
        nullable=False,
    )

    # 0 until the money has arrived.
    actual_amount: Mapped[int] = mapped_column(
        BigInteger,
        default=0,
        nullable=False,
    )

    # success, pending, failed, skipped
    status: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
    )

    # Why it was skipped or failed, such as insufficient_funds.
    reason: Mapped[str | None] = mapped_column(
        String(50),
        nullable=True,
    )

    transaction_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("transactions.id"),
        unique=True,
        nullable=True,
    )
