import uuid
from datetime import date, datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    String,
)
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql import func

from app.db.session import Base


class CollectionAccount(Base):
    """The bank account number a user's salary is paid into."""

    __tablename__ = "collection_accounts"

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True,
        default=uuid.uuid4,
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id"),
        unique=True,
        nullable=False,
    )

    # pending, active, failed
    status: Mapped[str] = mapped_column(
        String(20),
        default="pending",
        nullable=False,
    )

    provider_customer_id: Mapped[str | None] = mapped_column(
        String(50),
        nullable=True,
    )

    provider_customer_code: Mapped[str | None] = mapped_column(
        String(50),
        nullable=True,
    )

    provider_account_id: Mapped[str | None] = mapped_column(
        String(50),
        nullable=True,
    )

    # How we find the user when salary arrives.
    account_number: Mapped[str | None] = mapped_column(
        String(20),
        unique=True,
        nullable=True,
    )

    account_name: Mapped[str | None] = mapped_column(
        String(150),
        nullable=True,
    )

    bank_name: Mapped[str | None] = mapped_column(
        String(150),
        nullable=True,
    )

    failure_reason: Mapped[str | None] = mapped_column(
        String(100),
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
    def account_number_masked(self) -> str | None:
        if self.account_number is None:
            return None
        return "******" + self.account_number[-4:]


class SalaryProfile(Base):
    """What the user told us about their salary. Only for display."""

    __tablename__ = "salary_profiles"

    __table_args__ = (
        CheckConstraint(
            "payday BETWEEN 1 AND 31",
            name="ck_salary_profiles_payday",
        ),
        CheckConstraint(
            "monthly_salary > 0",
            name="ck_salary_profiles_monthly_salary",
        ),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id"),
        primary_key=True,
    )

    employer: Mapped[str | None] = mapped_column(
        String(120),
        nullable=True,
    )

    # Kobo. An estimate: it never decides how much is split.
    monthly_salary: Mapped[int | None] = mapped_column(
        BigInteger,
        nullable=True,
    )

    payday: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
    )

    # Lagos date. Changes only when payday changes.
    payday_set_on: Mapped[date] = mapped_column(
        Date,
        nullable=False,
    )
