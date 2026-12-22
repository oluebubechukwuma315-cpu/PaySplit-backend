import logging
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.errors import AppError
from app.integrations.payments import get_payment_provider
from app.integrations.payments.base import (
    PaymentProviderError,
    PaymentRejected,
)
from app.models.salary import CollectionAccount
from app.models.user import User
from app.schemas.salary import CollectionAccountOut
from app.services.auth import record_audit

logger = logging.getLogger(__name__)


def provider_unavailable() -> AppError:
    return AppError(
        503,
        "payment_provider_unavailable",
        "Our payment provider is temporarily unavailable. Please try again.",
    )


def build_account(row: CollectionAccount | None) -> CollectionAccountOut:
    if row is None:
        return CollectionAccountOut(
            status="not_created",
            account_number=None,
            account_name=None,
            bank_name=None,
        )

    return CollectionAccountOut(
        status=row.status,
        account_number=row.account_number,
        account_name=row.account_name,
        bank_name=row.bank_name,
    )


def get_collection_account(db: Session, user: User) -> CollectionAccountOut:
    return build_account(
        db.scalar(
            select(CollectionAccount).where(
                CollectionAccount.user_id == user.id
            )
        )
    )


def lock_account_row(db: Session, user_id: UUID) -> CollectionAccount:
    """Load the user's row and lock it, creating it on first use."""
    query = (
        select(CollectionAccount)
        .where(CollectionAccount.user_id == user_id)
        .with_for_update()
    )

    row = db.scalar(query)
    if row is not None:
        return row

    try:
        with db.begin_nested():
            db.add(CollectionAccount(user_id=user_id))
    except IntegrityError:
        # A second tap made it first. Wait for that request to finish.
        pass

    return db.scalars(query).one()


def set_up_with_provider(row: CollectionAccount, user: User) -> None:
    """Fill the row in from Paystack. Safe to repeat after a timeout."""
    provider = get_payment_provider()

    if row.provider_customer_code is None:
        customer = provider.create_customer(
            email=user.email,
            first_name=user.first_name,
            last_name=user.last_name,
            phone=user.phone_number,
        )
        row.provider_customer_id = customer.id
        row.provider_customer_code = customer.code

    # An earlier attempt may have worked just before a timeout.
    account = provider.find_account(
        row.provider_customer_id
    ) or provider.create_account(row.provider_customer_code)

    row.provider_account_id = account.id
    row.account_number = account.account_number
    row.account_name = account.account_name
    row.bank_name = account.bank_name
    row.status = "active"
    row.failure_reason = None


def create_collection_account(
    db: Session,
    user: User,
    ip: str | None = None,
    user_agent: str | None = None,
) -> CollectionAccountOut:
    # The row stays locked while we wait for Paystack. Only this user's
    # own second tap has to wait for it.
    row = lock_account_row(db, user.id)

    if row.status == "active":
        return build_account(row)

    try:
        set_up_with_provider(row, user)
        action = "collection_account_created"
    except PaymentRejected:
        row.status = "failed"
        row.failure_reason = "provider_refused"
        action = "collection_account_failed"
    except PaymentProviderError:
        # Keep the customer if we got that far, so a retry continues.
        row.status = "pending"
        db.commit()
        raise provider_unavailable() from None

    record_audit(
        db,
        action=action,
        user_id=user.id,
        ip=ip,
        user_agent=user_agent,
    )

    db.commit()

    return build_account(row)
