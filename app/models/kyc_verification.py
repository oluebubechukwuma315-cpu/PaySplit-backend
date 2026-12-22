
import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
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


class KycVerification(Base):
    __tablename__ = "kyc_verifications"

    __table_args__ = (
        Index(
            "uq_kyc_approved_id_number_hash",
            "id_number_hash",
            unique=True,
            postgresql_where=text("status = 'approved'"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True,
        default=uuid.uuid4,
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"),
        unique=True,
        nullable=False,
    )

    status: Mapped[str] = mapped_column(
        String(30),
        default="not_started",
        nullable=False,
    )

    reference: Mapped[str | None] = mapped_column(
        String(40),
        unique=True,
        nullable=True,
    )

    provider_status: Mapped[str | None] = mapped_column(
        String(20),
        nullable=True,
    )

    attempts: Mapped[int] = mapped_column(
        Integer,
        default=0,
        nullable=False,
    )

    id_type: Mapped[str | None] = mapped_column(
        String(10),
        nullable=True,
    )

    id_number_hash: Mapped[str | None] = mapped_column(
        String(64),
        nullable=True,
        index=True,
    )

    id_last4: Mapped[str | None] = mapped_column(
        String(4),
        nullable=True,
    )

    legal_first_name: Mapped[str | None] = mapped_column(
        String(100),
        nullable=True,
    )

    legal_last_name: Mapped[str | None] = mapped_column(
        String(100),
        nullable=True,
    )

    name_matches: Mapped[bool | None] = mapped_column(
        Boolean,
        nullable=True,
    )

    failure_reason: Mapped[str | None] = mapped_column(
        String(50),
        nullable=True,
    )

    approved_at: Mapped[datetime | None] = mapped_column(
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
