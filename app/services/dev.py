from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.errors import AppError
from app.integrations.email.base import EmailMessage
from app.integrations.payments import get_payment_provider
from app.integrations.payments.fake import FakePaymentProvider
from app.models.salary import CollectionAccount
from app.models.transaction import Transaction
from app.models.user import User
from app.schemas.salary import DevPayInOut
from app.services.email_queue import queue_email
from app.services.salary import record_salary
from app.services.splits import split_if_due


def receive_fake_salary(
    db: Session,
    provider: FakePaymentProvider,
    account: CollectionAccount,
    amount: int,
) -> Transaction:
    """Pay the fake provider, then record it the way a webhook would."""
    payment = provider.receive_payment(
        account.account_number,
        account.provider_customer_code,
        amount,
    )
    transaction = record_salary(db, payment.reference)
    split_if_due(db, transaction)
    return transaction


def queue_test_email(db: Session, to: str) -> None:
    works = "If you can read this, email sending is wired up."
    queue_email(
        db,
        EmailMessage(
            to, "PaySplit email setup works", f"<p>{works}</p>", works
        ),
    )
    db.commit()


def make_fake_pay_in(db: Session, user: User, amount: int) -> DevPayInOut:
    provider = get_payment_provider()

    if settings.app_env != "local" or not isinstance(
        provider, FakePaymentProvider
    ):
        raise AppError(404, "not_found", "Not found.")

    account = db.scalar(
        select(CollectionAccount).where(
            CollectionAccount.user_id == user.id,
            CollectionAccount.status == "active",
        )
    )

    if account is None:
        raise AppError(
            409,
            "no_salary_account",
            "Create a collection account first.",
        )

    transaction = receive_fake_salary(db, provider, account, amount)

    return DevPayInOut(
        reference=transaction.reference,
        amount=transaction.amount,
    )
