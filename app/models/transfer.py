import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, Integer, String, text
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql import func

from app.db.session import Base


class Transfer(Base):
    """How far we've got with sending one transaction to a bank."""

    __tablename__ = "transfers"

    __table_args__ = (
        # Finished transfers aren't in here, so the worker's search
        # stays fast.
        Index(
            "ix_transfers_next_attempt_at",
            "next_attempt_at",
            postgresql_where=text("next_attempt_at IS NOT NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True,
        default=uuid.uuid4,
    )

    # The transaction's reference is what we send to Paystack.
    transaction_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("transactions.id"),
        unique=True,
        nullable=False,
    )

    beneficiary_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("beneficiaries.id"),
        nullable=False,
        index=True,
    )

    # Where we actually sent it. Never changes once it's set, even if
    # the user edits the beneficiary.
    recipient_code: Mapped[str | None] = mapped_column(
        String(50),
        nullable=True,
    )

    # Which account that was, for the receipt. The beneficiary may be
    # edited later. Empty for transfers made before we kept this.
    account_name: Mapped[str | None] = mapped_column(
        String(150),
        nullable=True,
    )

    bank_name: Mapped[str | None] = mapped_column(
        String(200),
        nullable=True,
    )

    account_last4: Mapped[str | None] = mapped_column(
        String(4),
        nullable=True,
    )

    # Paystack's TRF_... Once this is set, Paystack has the transfer.
    transfer_code: Mapped[str | None] = mapped_column(
        String(50),
        nullable=True,
    )

    # How many times we've asked Paystack to send it. Counted before the
    # call, so more than 0 means it may have been sent.
    attempts: Mapped[int] = mapped_column(
        Integer,
        default=0,
        nullable=False,
    )

    last_sent_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    # How many times we couldn't find out what happened.
    failures: Mapped[int] = mapped_column(
        Integer,
        default=0,
        nullable=False,
    )

    # Short, for support. Never what Paystack wrote.
    last_error: Mapped[str | None] = mapped_column(
        String(200),
        nullable=True,
    )

    # When the worker looks at it next. Empty when it's finished.
    next_attempt_at: Mapped[datetime | None] = mapped_column(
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
