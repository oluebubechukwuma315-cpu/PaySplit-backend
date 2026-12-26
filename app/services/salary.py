import logging
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.clock import lagos_midnight, lagos_today
from app.integrations.payments import get_payment_provider
from app.integrations.payments.base import ProviderPayment
from app.models.salary import CollectionAccount, SalaryProfile
from app.models.transaction import Transaction
from app.models.user import User
from app.schemas.salary import SalaryProfileOut, SalaryProfileRequest
from app.services.auth import record_audit, send_if_due
from app.services.kyc import is_kyc_approved
from app.services.ledger import (
    get_or_create_account,
    new_reference,
    post_journal,
)
from app.services.messages import salary_received
from app.services.pay_in_matching import confirm_pay_in
from app.services.payday import expected_salary
from app.services.split_rule import active_rules

logger = logging.getLogger(__name__)


# ---------------------------------------------------------
# SALARY PROFILE
# ---------------------------------------------------------

def salary_received_this_month(db: Session, user: User) -> bool:
    month_start = lagos_midnight(lagos_today().replace(day=1))

    return db.scalar(
        select(Transaction.id)
        .where(
            Transaction.user_id == user.id,
            Transaction.type == "salary_in",
            Transaction.status == "success",
            Transaction.completed_at >= month_start,
        )
        .limit(1)
    ) is not None


def get_salary_profile(db: Session, user: User) -> SalaryProfileOut:
    profile = db.get(SalaryProfile, user.id)

    if profile is None:
        return SalaryProfileOut(
            employer=None,
            monthly_salary=None,
            payday=None,
            next_expected_date=None,
            salary_status="not_set",
        )

    expected_date, status = expected_salary(
        today=lagos_today(),
        payday=profile.payday,
        set_on=profile.payday_set_on,
        received_this_month=salary_received_this_month(db, user),
    )

    return SalaryProfileOut(
        employer=profile.employer,
        monthly_salary=profile.monthly_salary,
        payday=profile.payday,
        next_expected_date=expected_date,
        salary_status=status,
    )


def save_salary_profile(
    db: Session,
    user: User,
    data: SalaryProfileRequest,
    ip: str | None = None,
    user_agent: str | None = None,
) -> SalaryProfileOut:
    # Lock the user, so two first saves can't both insert a row.
    db.execute(select(User.id).where(User.id == user.id).with_for_update())

    profile = db.get(SalaryProfile, user.id)

    if profile is None:
        profile = SalaryProfile(user_id=user.id)
        db.add(profile)

    if profile.payday != data.payday:
        profile.payday = data.payday
        profile.payday_set_on = lagos_today()

    profile.employer = data.employer
    profile.monthly_salary = data.monthly_salary

    record_audit(
        db,
        action="salary_profile_updated",
        user_id=user.id,
        ip=ip,
        user_agent=user_agent,
    )

    db.commit()

    return get_salary_profile(db, user)


# ---------------------------------------------------------
# RECORD A SALARY
# ---------------------------------------------------------

def find_salary(db: Session, provider_reference: str) -> Transaction | None:
    return db.scalar(
        select(Transaction).where(
            Transaction.type == "salary_in",
            Transaction.provider_reference == provider_reference,
        )
    )


def find_owner(
    db: Session,
    payment: ProviderPayment,
) -> CollectionAccount | None:
    """Whose salary is this? Both the account and the customer must match."""
    if not payment.account_number or not payment.customer_code:
        return None

    return db.scalar(
        select(CollectionAccount).where(
            CollectionAccount.account_number == payment.account_number,
            CollectionAccount.provider_customer_code == payment.customer_code,
        )
    )


def record_salary(db: Session, provider_reference: str) -> Transaction | None:
    """Ask Paystack about this payment and record it once.

    The only way salary enters the ledger. Safe to call many times.
    Returns None if there is nothing to record. Raises
    PaymentProviderError or PaymentRejected if we couldn't find out.
    """
    recorded = find_salary(db, provider_reference)
    if recorded is not None:
        return recorded

    payment = get_payment_provider().get_payment(provider_reference)

    if (
        payment is None
        or payment.status != "success"
        or payment.currency != "NGN"
        or payment.channel != "dedicated_nuban"
        or payment.amount <= 0
        or payment.fee < 0
    ):
        logger.info("Not a salary payment: reference=%s", provider_reference)
        return None

    owner = find_owner(db, payment)

    if owner is None:
        # Real money that belongs to nobody we know. Someone must look.
        logger.error(
            "Salary has no matching account: reference=%s",
            provider_reference,
        )
        return None

    profile = db.get(SalaryProfile, owner.user_id)
    user = db.get(User, owner.user_id)

    transaction = Transaction(
        user_id=owner.user_id,
        reference=new_reference(),
        type="salary_in",
        status="success",
        amount=payment.amount,
        description="Salary",
        source_name=profile.employer if profile else None,
        destination_name="Salary account",
        provider_reference=provider_reference,
        completed_at=payment.paid_at or datetime.now(UTC),
        # Decided now. A rule made next week must not split this salary
        # as a surprise. It waits for Run Now instead.
        auto_split_due=(
            is_kyc_approved(db, user) and bool(active_rules(db, user))
        ),
    )
    db.add(transaction)

    try:
        db.flush()
    except IntegrityError:
        # The same webhook arrived twice at once, and the other one won.
        db.rollback()
        recorded = find_salary(db, provider_reference)
        if recorded is None:
            raise
        return recorded

    salary = get_or_create_account(db, "salary", owner.user_id)
    provider_balance = get_or_create_account(db, "provider_balance")

    lines = [
        (provider_balance, "debit", payment.amount),
        (salary, "credit", payment.amount),
    ]

    # PaySplit pays the fee, so it never touches the user's salary.
    if payment.fee > 0:
        fees = get_or_create_account(db, "provider_fees")
        lines += [
            (fees, "debit", payment.fee),
            (provider_balance, "credit", payment.fee),
        ]

    post_journal(db, transaction, "post", lines)
    confirm_pay_in(db, transaction)

    record_audit(db, action="salary_received", user_id=owner.user_id)
    email = salary_received(db, user, transaction)

    db.commit()
    send_if_due(email)

    return transaction
