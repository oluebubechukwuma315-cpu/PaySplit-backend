"""The numbers on the first screen. Only reads.

Everything is added up when it's asked for. Stored totals would drift.
A month is a month in Lagos, and money counts when it arrived.
"""

import calendar
from datetime import date, timedelta
from uuid import UUID

from sqlalchemy import func, literal_column, select
from sqlalchemy.orm import Session

from app.core.clock import lagos_days, lagos_today
from app.core.errors import AppError
from app.models.destination import Beneficiary, Wallet
from app.models.ledger import LedgerAccount, LedgerEntry
from app.models.salary import CollectionAccount
from app.models.split_rule import SplitRule
from app.models.transaction import Transaction
from app.models.user import User
from app.schemas.dashboard import (
    AllocatedOut,
    CashFlowMonthOut,
    DashboardOut,
    NextSplitOut,
    PeriodOut,
    RemainingOut,
    SalaryAccountOut,
    SetupOut,
    SetupStepOut,
    WalletsOut,
)
from app.schemas.salary import SalaryProfileOut
from app.schemas.transaction import TransactionItemOut
from app.services.kyc import is_kyc_approved
from app.services.ledger import SIGNED_AMOUNT
from app.services.period import check_period
from app.services.salary import get_salary_profile
from app.services.splits import waiting_payins
from app.services.transactions import newest_first
from app.services.wallet import build_wallet

WALLETS_SHOWN = 3
TRANSACTIONS_SHOWN = 5
MAX_MONTHS = 24


# ---------------------------------------------------------
# NUMBERS
# ---------------------------------------------------------

def choose_period(first: date | None, last: date | None) -> tuple[date, date]:
    """Both dates, or neither for this month."""
    if (first is None) != (last is None):
        raise AppError(422, "invalid_period", "Send both from and to.")

    if first is None:
        first = lagos_today().replace(day=1)
        last = first.replace(
            day=calendar.monthrange(first.year, first.month)[1]
        )

    check_period(first, last)
    return first, last


def arrived_by_type(
    db: Session,
    user: User,
    first: date,
    last: date,
) -> dict[str, int]:
    """What arrived in this period, for each type of transaction."""
    start, end = lagos_days(first, last)
    rows = db.execute(
        select(Transaction.type, func.sum(Transaction.amount))
        .where(
            Transaction.user_id == user.id,
            Transaction.status == "success",
            Transaction.completed_at >= start,
            Transaction.completed_at < end,
        )
        .group_by(Transaction.type)
    )
    return {type_: int(total) for type_, total in rows}


def current_balances(db: Session, user: User) -> dict[UUID | None, int]:
    """Every wallet's balance by its id, and salary under None."""
    rows = db.execute(
        select(LedgerAccount.wallet_id, func.sum(SIGNED_AMOUNT))
        .join(LedgerEntry, LedgerEntry.account_id == LedgerAccount.id)
        .where(LedgerAccount.user_id == user.id)
        .group_by(LedgerAccount.wallet_id)
    )
    return {wallet_id: int(total) for wallet_id, total in rows}


def look_around(db: Session, user: User) -> tuple[bool, int, bool]:
    """Any beneficiary? How many active rules? Is a salary waiting?"""
    return tuple(
        db.execute(
            select(
                select(Beneficiary.id)
                .where(
                    Beneficiary.user_id == user.id,
                    Beneficiary.archived_at.is_(None),
                )
                .exists(),
                select(func.count(SplitRule.id))
                .where(
                    SplitRule.user_id == user.id,
                    SplitRule.status == "active",
                    SplitRule.deleted_at.is_(None),
                )
                .scalar_subquery(),
                waiting_payins(user).exists(),
            )
        ).one()
    )


# ---------------------------------------------------------
# PARTS OF THE SCREEN
# ---------------------------------------------------------

def build_setup(verified: bool, checklist_done: bool) -> SetupOut:
    steps = [
        SetupStepOut(key="signup", done=True),
        SetupStepOut(key="kyc", done=verified),
        SetupStepOut(key="setup_checklist", done=checklist_done),
    ]
    done = sum(step.done for step in steps)
    return SetupOut(percent=done * 100 // len(steps), steps=steps)


def build_salary_account(
    account: CollectionAccount | None,
    balance: int,
) -> SalaryAccountOut:
    number = account.account_number if account else None

    return SalaryAccountOut(
        status=account.status if account else "not_created",
        account_number_masked="******" + number[-4:] if number else None,
        account_name=account.account_name if account else None,
        balance=balance,
    )


def build_split_of_salary(
    arrived: dict[str, int],
    active_rules: int,
) -> tuple[AllocatedOut, RemainingOut]:
    salary = arrived.get("salary_in", 0)
    to_wallets = arrived.get("wallet_allocation", 0)
    to_beneficiaries = arrived.get("beneficiary_transfer", 0)
    total = to_wallets + to_beneficiaries

    percent = total * 100 // salary if salary else None

    return (
        AllocatedOut(
            total=total,
            to_wallets=to_wallets,
            to_beneficiaries=to_beneficiaries,
            percent_of_salary=percent,
            active_rules=active_rules,
        ),
        # Last month's salary can still be arriving at a bank this month,
        # so more can go out than came in.
        RemainingOut(
            amount=max(0, salary - total),
            percent=None if percent is None else max(0, 100 - percent),
        ),
    )


def build_next_split(profile: SalaryProfileOut, waiting: bool) -> NextSplitOut:
    return NextSplitOut(
        date=profile.next_expected_date,
        salary_status=profile.salary_status,
        funds="available" if waiting else "unavailable",
    )


# ---------------------------------------------------------
# DASHBOARD
# ---------------------------------------------------------

def get_dashboard(
    db: Session,
    user: User,
    first: date | None,
    last: date | None,
) -> DashboardOut:
    first, last = choose_period(first, last)

    profile = get_salary_profile(db, user)
    account = db.scalar(
        select(CollectionAccount).where(CollectionAccount.user_id == user.id)
    )
    wallets = db.scalars(
        select(Wallet)
        .where(Wallet.user_id == user.id, Wallet.archived_at.is_(None))
        .order_by(Wallet.created_at, Wallet.id)
    ).all()
    has_beneficiary, active_rules, waiting = look_around(db, user)
    balances = current_balances(db, user)
    salary_balance = balances.pop(None, 0)
    arrived = arrived_by_type(db, user, first, last)
    allocated, remaining = build_split_of_salary(arrived, active_rules)
    recent = db.scalars(newest_first(user).limit(TRANSACTIONS_SHOWN)).all()

    return DashboardOut(
        period=PeriodOut(from_=first, to=last),
        setup=build_setup(
            verified=is_kyc_approved(db, user),
            checklist_done=(
                profile.salary_status != "not_set"
                and (bool(wallets) or has_beneficiary)
                and active_rules > 0
            ),
        ),
        salary_account=build_salary_account(account, salary_balance),
        salary_received=arrived.get("salary_in", 0),
        allocated=allocated,
        remaining=remaining,
        wallets=WalletsOut(
            total=sum(balances.values()),
            count=len(wallets),
            with_target=sum(w.target_amount is not None for w in wallets),
            items=[
                build_wallet(wallet, balances.get(wallet.id, 0))
                for wallet in wallets[:WALLETS_SHOWN]
            ],
        ),
        next_split=build_next_split(profile, waiting),
        recent_transactions=[
            TransactionItemOut.model_validate(row) for row in recent
        ],
    )


# ---------------------------------------------------------
# CHART
# ---------------------------------------------------------

def months_between(first: date, last: date) -> list[date]:
    """The first day of each month, both ends included."""
    count = (last.year - first.year) * 12 + last.month - first.month + 1
    return [
        date(
            first.year + (first.month - 1 + i) // 12,
            (first.month - 1 + i) % 12 + 1,
            1,
        )
        for i in range(count)
    ]


def get_cash_flow(
    db: Session,
    user: User,
    first_month: str,
    last_month: str,
) -> list[CashFlowMonthOut]:
    first = date.fromisoformat(f"{first_month}-01")
    last = date.fromisoformat(f"{last_month}-01")
    check_period(first, last)

    months = months_between(first, last)
    if len(months) > MAX_MONTHS:
        raise AppError(
            422, "invalid_period", f"Ask for {MAX_MONTHS} months at most."
        )

    # The day before the next month starts.
    end_of_last = (last + timedelta(days=32)).replace(day=1) - timedelta(days=1)
    start, end = lagos_days(first, end_of_last)

    month = func.to_char(
        func.timezone(
            literal_column("'Africa/Lagos'"), Transaction.completed_at
        ),
        literal_column("'YYYY-MM'"),
    )
    rows = db.execute(
        select(month, Transaction.type, func.sum(Transaction.amount))
        .where(
            Transaction.user_id == user.id,
            Transaction.status == "success",
            Transaction.type.in_(["wallet_allocation", "beneficiary_transfer"]),
            Transaction.completed_at >= start,
            Transaction.completed_at < end,
        )
        .group_by(month, Transaction.type)
    )
    totals = {(name, type_): int(total) for name, type_, total in rows}

    # Months with nothing are there too, as zeros.
    return [
        CashFlowMonthOut(
            month=name,
            to_wallets=totals.get((name, "wallet_allocation"), 0),
            to_beneficiaries=totals.get((name, "beneficiary_transfer"), 0),
        )
        for name in (f"{day:%Y-%m}" for day in months)
    ]
