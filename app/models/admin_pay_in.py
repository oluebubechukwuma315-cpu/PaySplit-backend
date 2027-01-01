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
    text,
)
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql import func

from app.db.session import Base


class AdminPayIn(Base):
    """A test salary that an admin expects. It isn't money.

    The money is the transaction it's linked to, once that arrives.
    """

    __tablename__ = "admin_pay_ins"

    __table_args__ = (
        CheckConstraint("amount > 0", name="ck_admin_pay_ins_amount"),
        CheckConstraint(
            "(status = 'confirmed') = (transaction_id IS NOT NULL)",
            name="ck_admin_pay_ins_confirmed",
        ),
        UniqueConstraint(
            "admin_id",
            "idempotency_key",
            name="uq_admin_pay_ins_admin_idempotency_key",
        ),
        # Every salary looks here, so keep it small.
        Index(
            "ix_admin_pay_ins_waiting",
            "user_id",
            "amount",
            postgresql_where=text("status = 'submitted'"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True,
        default=uuid.uuid4,
    )

    admin_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id"),
        nullable=False,
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id"),
        nullable=False,
    )

    # Kobo.
    amount: Mapped[int] = mapped_column(
        BigInteger,
        nullable=False,
    )

    # submitted, confirmed, expired
    status: Mapped[str] = mapped_column(
        String(20),
        default="submitted",
        nullable=False,
    )

    # The salary it became.
    transaction_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("transactions.id"),
        unique=True,
        nullable=True,
    )

    idempotency_key: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )

    confirmed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
