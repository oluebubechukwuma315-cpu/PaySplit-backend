"""Every salary on the platform, for admins. Only reads."""

from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import Row, Select, func, or_, select
from sqlalchemy.orm import Session

from app.core.errors import AppError
from app.db.pagination import PAGE_SIZE, fetch_page
from app.models.admin_pay_in import AdminPayIn
from app.models.split import SplitExecution
from app.models.transaction import Transaction
from app.models.user import User
from app.schemas.admin import (
    AdminOverviewOut,
    AdminTransactionOut,
    SalaryPaidOut,
    SalaryPaymentDetailOut,
    SalaryPaymentOut,
)
from app.schemas.common import Page
from app.schemas.split import SplitDetailOut
from app.schemas.transaction import TransactionItemOut
from app.services.admin_users import (
    build_person,
    count_users,
    matches_person,
    recent_users,
)
from app.services.period import check_period
from app.services.splits import get_split
from app.services.transactions import (
    TransactionFilters,
    apply_filters,
    list_transactions,
)

SHOWN_IN_OVERVIEW = 5


def find_test_pay_ins(
    db: Session,
    transaction_ids: list[UUID],
) -> dict[UUID, UUID]:
    """Which of these salaries did an admin start? And their pay-ins."""
    rows = db.execute(
        select(AdminPayIn.transaction_id, AdminPayIn.id).where(
            AdminPayIn.transaction_id.in_(transaction_ids)
        )
    )
    return dict(rows.all())


# ---------------------------------------------------------
# SALARY PAYMENTS
# ---------------------------------------------------------

def salaries() -> Select:
    return (
        select(Transaction, User, SplitExecution)
        .join(User, User.id == Transaction.user_id)
        .outerjoin(SplitExecution, SplitExecution.payin_id == Transaction.id)
        .where(Transaction.type == "salary_in")
        .order_by(Transaction.created_at.desc(), Transaction.id.desc())
    )


def build_payments(
    db: Session,
    rows: Sequence[Row],
) -> list[SalaryPaymentOut]:
    tests = find_test_pay_ins(db, [row.Transaction.id for row in rows])

    return [
        SalaryPaymentOut(
            **TransactionItemOut.model_validate(transaction).model_dump(),
            is_test=transaction.id in tests,
            user=build_person(user),
            provider_reference=transaction.provider_reference,
            split_status=split.status if split else None,
        )
        for transaction, user, split in rows
    ]


def list_salary_payments(
    db: Session,
    search: str,
    filters: TransactionFilters,
    page: int,
) -> Page[SalaryPaymentOut]:
    """search looks at the user too, which filters.search doesn't."""
    check_period(filters.first_day, filters.last_day)

    query = apply_filters(salaries(), filters)
    if search:
        query = query.where(
            or_(
                matches_person(search),
                Transaction.reference.icontains(search, autoescape=True),
                Transaction.provider_reference.icontains(
                    search, autoescape=True
                ),
            )
        )
    rows, total = fetch_page(db, query, page)

    return Page(
        items=build_payments(db, rows),
        page=page,
        page_size=PAGE_SIZE,
        total=total,
    )


def split_and_rest(
    db: Session,
    user: User,
    salary: Transaction,
    execution: SplitExecution | None,
) -> tuple[SplitDetailOut | None, int]:
    """The split of this salary, and what stayed in the salary account."""
    if execution is None:
        return None, salary.amount

    split = get_split(db, user, execution.id)
    return split, split.remaining


def get_salary_payment(
    db: Session,
    transaction_id: UUID,
) -> SalaryPaymentDetailOut:
    row = db.execute(
        salaries().where(Transaction.id == transaction_id)
    ).one_or_none()
    if row is None:
        raise AppError(
            404, "salary_payment_not_found", "Salary payment not found."
        )

    transaction, user, execution = row
    split, remaining = split_and_rest(db, user, transaction, execution)

    return SalaryPaymentDetailOut(
        **build_payments(db, [row])[0].model_dump(),
        split=split,
        remaining=remaining,
        pay_in_id=find_test_pay_ins(db, [transaction.id]).get(transaction.id),
    )


# ---------------------------------------------------------
# ONE USER'S TRANSACTIONS
# ---------------------------------------------------------

def list_user_transactions(
    db: Session,
    user: User,
    filters: TransactionFilters,
    page: int,
) -> Page[AdminTransactionOut]:
    """What the user sees, with test salaries marked."""
    result = list_transactions(db, user, filters, page)
    tests = find_test_pay_ins(db, [item.id for item in result.items])

    return Page(
        items=[
            AdminTransactionOut(**item.model_dump(), is_test=item.id in tests)
            for item in result.items
        ],
        page=result.page,
        page_size=result.page_size,
        total=result.total,
    )


# ---------------------------------------------------------
# OVERVIEW
# ---------------------------------------------------------

def count_salary_paid(db: Session) -> SalaryPaidOut:
    is_test = AdminPayIn.id.is_not(None)
    total, from_tests, users = db.execute(
        select(
            func.coalesce(func.sum(Transaction.amount), 0),
            func.coalesce(func.sum(Transaction.amount).filter(is_test), 0),
            func.count(Transaction.user_id.distinct()),
        )
        .outerjoin(AdminPayIn, AdminPayIn.transaction_id == Transaction.id)
        .where(
            Transaction.type == "salary_in",
            Transaction.status == "success",
        )
    ).one()

    return SalaryPaidOut(
        total=int(total),
        from_test_pay_ins=int(from_tests),
        users_paid=users,
    )


def get_overview(db: Session) -> AdminOverviewOut:
    recent = db.execute(salaries().limit(SHOWN_IN_OVERVIEW)).all()

    return AdminOverviewOut(
        users=count_users(db),
        salary_paid=count_salary_paid(db),
        recent_users=recent_users(db, SHOWN_IN_OVERVIEW),
        recent_salary_payments=build_payments(db, recent),
    )
