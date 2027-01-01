"""Test salaries that admins start.

Nothing here touches the ledger. We only write down what we expect. The
money counts when the payment provider confirms it, in record_salary,
like any other salary.
"""

from uuid import UUID

from sqlalchemy import Row, Select, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, aliased

from app.core.client import ClientInfo
from app.core.config import settings
from app.core.errors import AppError
from app.core.text import format_naira
from app.db.pagination import PAGE_SIZE, fetch_page
from app.integrations.payments import get_payment_provider
from app.integrations.payments.fake import FakePaymentProvider
from app.models.admin_pay_in import AdminPayIn
from app.models.salary import CollectionAccount
from app.models.split import SplitExecution
from app.models.transaction import Transaction
from app.models.user import User
from app.schemas.admin import (
    PayInDetailOut,
    PayInOut,
    PayInRequest,
    PayToOut,
)
from app.schemas.common import Page
from app.services.admin_salaries import split_and_rest
from app.services.admin_users import (
    build_person,
    find_customer_row,
    why_no_pay_in,
)
from app.services.audit import audit
from app.services.dev import receive_fake_salary
from app.services.idempotency import check_idempotency_key, key_reused

Admin = aliased(User)

WHY_NOT = {
    "kyc_not_approved": "This user's identity isn't verified.",
    "no_salary_account": "This user has no salary account yet.",
    "account_inactive": "This user's account isn't active.",
}


# ---------------------------------------------------------
# READ
# ---------------------------------------------------------

def pay_ins() -> Select:
    return (
        select(AdminPayIn, User, Admin, Transaction, SplitExecution)
        .join(User, User.id == AdminPayIn.user_id)
        .join(Admin, Admin.id == AdminPayIn.admin_id)
        .outerjoin(Transaction, Transaction.id == AdminPayIn.transaction_id)
        .outerjoin(SplitExecution, SplitExecution.payin_id == Transaction.id)
        .order_by(AdminPayIn.created_at.desc(), AdminPayIn.id.desc())
    )


def build_pay_in(row: Row) -> PayInOut:
    pay_in, user, admin, salary, split = row

    return PayInOut(
        id=pay_in.id,
        status=pay_in.status,
        user=build_person(user),
        admin=build_person(admin),
        amount_submitted=pay_in.amount,
        amount_confirmed=salary.amount if salary else None,
        provider_reference=salary.provider_reference if salary else None,
        salary_payment_id=salary.id if salary else None,
        split_status=split.status if split else None,
        created_at=pay_in.created_at,
        confirmed_at=pay_in.confirmed_at,
    )


def list_pay_ins(db: Session, page: int) -> Page[PayInOut]:
    rows, total = fetch_page(db, pay_ins(), page)

    return Page(
        items=[build_pay_in(row) for row in rows],
        page=page,
        page_size=PAGE_SIZE,
        total=total,
    )


def where_to_pay(db: Session, pay_in: AdminPayIn) -> PayToOut:
    account = db.scalars(
        select(CollectionAccount).where(
            CollectionAccount.user_id == pay_in.user_id
        )
    ).one()
    amount = format_naira(pay_in.amount)

    return PayToOut(
        account_number=account.account_number,
        account_name=account.account_name,
        bank_name=account.bank_name,
        instructions=(
            f"In Paystack's demo bank, send exactly {amount} to this account"
            " within 24 hours. Then open this pay-in again."
        ),
    )


def get_pay_in(db: Session, pay_in_id: UUID) -> PayInDetailOut:
    row = db.execute(
        pay_ins()
        .where(AdminPayIn.id == pay_in_id)
        # It may have been confirmed since this session last saw it.
        .execution_options(populate_existing=True)
    ).one_or_none()
    if row is None:
        raise AppError(404, "pay_in_not_found", "Pay-in not found.")

    pay_in, user, _, salary, execution = row
    split = remaining = None
    if salary is not None:
        split, remaining = split_and_rest(db, user, salary, execution)

    return PayInDetailOut(
        **build_pay_in(row).model_dump(),
        pay_to=(
            where_to_pay(db, pay_in) if pay_in.status == "submitted" else None
        ),
        split=split,
        remaining=remaining,
    )


# ---------------------------------------------------------
# START
# ---------------------------------------------------------

def refuse_real_money() -> None:
    if settings.payment_provider == "fake":
        return

    if not settings.paystack_secret_key.startswith("sk_test_"):
        raise AppError(
            403,
            "test_mode_only",
            "Test pay-ins only work with a Paystack test key.",
        )


def find_earlier(
    db: Session,
    admin: User,
    key: str,
    data: PayInRequest,
) -> AdminPayIn | None:
    earlier = db.scalar(
        select(AdminPayIn).where(
            AdminPayIn.admin_id == admin.id,
            AdminPayIn.idempotency_key == key,
        )
    )
    if earlier is not None and (earlier.user_id, earlier.amount) != (
        data.user_id,
        data.amount,
    ):
        raise key_reused()

    return earlier


def start_pay_in(
    db: Session,
    admin: User,
    data: PayInRequest,
    idempotency_key: str | None,
    client: ClientInfo,
) -> PayInDetailOut:
    refuse_real_money()
    key = check_idempotency_key(idempotency_key)

    earlier = find_earlier(db, admin, key, data)
    if earlier is not None:
        return get_pay_in(db, earlier.id)

    user, kyc, account, _ = find_customer_row(db, data.user_id)
    reason = why_no_pay_in(user, kyc, account)
    if reason is not None:
        raise AppError(409, "user_not_eligible", WHY_NOT[reason])

    pay_in = AdminPayIn(
        admin_id=admin.id,
        user_id=user.id,
        amount=data.amount,
        idempotency_key=key,
    )
    db.add(pay_in)

    try:
        db.flush()
    except IntegrityError:
        # The same request arrived twice at once, and the other one won.
        db.rollback()
        earlier = find_earlier(db, admin, key, data)
        if earlier is None:
            raise
        return get_pay_in(db, earlier.id)

    details = {
        "pay_in_id": str(pay_in.id),
        "user_id": str(user.id),
        "amount": data.amount,
    }
    audit(db, "admin_pay_in_started", admin, client, details)
    db.commit()

    # Offline there's no demo bank, so the fake pays by itself.
    provider = get_payment_provider()
    if isinstance(provider, FakePaymentProvider):
        receive_fake_salary(db, provider, account, data.amount)

    return get_pay_in(db, pay_in.id)
