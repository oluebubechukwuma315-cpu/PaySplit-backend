"""Messages that nothing triggers, except the calendar.

The worker calls both jobs. Each runs once a day.
"""

import calendar
import logging
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import Select, func, select
from sqlalchemy.orm import Session, sessionmaker

from app.core.clock import lagos_days, lagos_midnight, lagos_now, lagos_today
from app.core.text import format_day, format_naira
from app.integrations.email.base import EmailMessage
from app.models.kyc_verification import KycVerification
from app.models.notification import Notification
from app.models.salary import SalaryProfile
from app.models.split_rule import SplitRule
from app.models.transaction import Transaction
from app.models.user import User
from app.services.auth import send_if_due
from app.services.dashboard import get_dashboard
from app.services.job_runs import finish_run, start_run, tomorrow_at
from app.services.notifications import MessageType, notify

logger = logging.getLogger(__name__)

# Lagos time. Nobody wants these at night.
SEND_FROM_HOUR = 8

# Emails take a moment each, and transfers must not wait for all of them.
MAX_PER_RUN = 50

# After this, last month's summary is old news.
LAST_SUMMARY_DAY = 7

Tell = Callable[[Session, User], EmailMessage | None]


def not_told_yet(query: Select, type_: MessageType, period: str) -> Select:
    """Leave out users who already have this message."""
    key = func.concat(f"{type_}:", User.id, f":{period}")
    return query.where(
        ~select(Notification.id).where(Notification.event_key == key).exists()
    )


def tell_everyone(
    new_session: sessionmaker,
    job: str,
    users: Select,
    tell: Tell,
) -> None:
    """Tell each of these users, a batch at a time."""
    started_at = datetime.now(UTC)
    with new_session() as db:
        if start_run(db, job) is None:
            return
        user_ids = db.scalars(users.order_by(User.id).limit(MAX_PER_RUN)).all()

    all_told = True
    for user_id in user_ids:
        # Their own session, so one bad user can't stop the others.
        with new_session() as db:
            try:
                email = tell(db, db.get(User, user_id))
                db.commit()
            except Exception:
                db.rollback()
                logger.exception("Not told: job=%s user=%s", job, user_id)
                all_told = False
            else:
                send_if_due(email)

    if not all_told:
        # start_run already planned another try.
        return

    more_waiting = len(user_ids) == MAX_PER_RUN
    with new_session() as db:
        finish_run(
            db,
            job,
            started_at,
            started_at if more_waiting else tomorrow_at(SEND_FROM_HOUR),
        )


# ---------------------------------------------------------
# THE DAY BEFORE PAYDAY
# ---------------------------------------------------------

def paid_on(day: date) -> list[int]:
    """The paydays that fall on this day. 31 is 30 April, too."""
    last = calendar.monthrange(day.year, day.month)[1]
    return list(range(day.day, 32)) if day.day == last else [day.day]


def users_paid_on(day: date) -> Select:
    """Users whose salary should come this day, and would be split."""
    query = (
        select(User.id)
        .join(SalaryProfile, SalaryProfile.user_id == User.id)
        .join(KycVerification, KycVerification.user_id == User.id)
        .where(
            User.is_active,
            KycVerification.status == "approved",
            SalaryProfile.payday.in_(paid_on(day)),
            select(SplitRule.id)
            .where(
                SplitRule.user_id == User.id,
                SplitRule.status == "active",
                SplitRule.deleted_at.is_(None),
            )
            .exists(),
            # Not when this month's salary came early.
            ~select(Transaction.id)
            .where(
                Transaction.user_id == User.id,
                Transaction.type == "salary_in",
                Transaction.status == "success",
                Transaction.completed_at >= lagos_midnight(day.replace(day=1)),
            )
            .exists(),
        )
    )
    return not_told_yet(query, "upcoming_split", str(day))


def remind_before_payday(new_session: sessionmaker) -> None:
    if lagos_now().hour < SEND_FROM_HOUR:
        return

    payday = lagos_today() + timedelta(days=1)

    def tell(db: Session, user: User) -> EmailMessage | None:
        return notify(
            db,
            user,
            "upcoming_split",
            f"{user.id}:{payday}",
            title="Payday is tomorrow",
            body=(
                f"We expect your salary on {format_day(payday)}. Your split"
                " rules will run when it arrives."
            ),
        )

    tell_everyone(new_session, "payday_reminder", users_paid_on(payday), tell)


# ---------------------------------------------------------
# MONTHLY SUMMARY
# ---------------------------------------------------------

def users_with_money_in(first: date, last: date) -> Select:
    start, end = lagos_days(first, last)
    query = select(User.id).where(
        User.is_active,
        select(Transaction.id)
        .where(
            Transaction.user_id == User.id,
            Transaction.type != "wallet_to_salary",
            Transaction.completed_at >= start,
            Transaction.completed_at < end,
        )
        .exists(),
    )
    return not_told_yet(query, "monthly_summary", f"{first:%Y-%m}")


def failed_line(db: Session, user: User, first: date, last: date) -> list[str]:
    start, end = lagos_days(first, last)
    count, total = db.execute(
        select(
            func.count(), func.coalesce(func.sum(Transaction.amount), 0)
        ).where(
            Transaction.user_id == user.id,
            Transaction.type == "beneficiary_transfer",
            Transaction.status.in_(["failed", "reversed"]),
            Transaction.completed_at >= start,
            Transaction.completed_at < end,
        )
    ).one()

    if count == 0:
        return []
    returned = format_naira(int(total))
    line = (
        f"Transfers that didn't go through: {count}. {returned} went back to"
        " your salary account."
    )
    return [line]


def send_monthly_summaries(new_session: sessionmaker) -> None:
    today = lagos_today()
    if today.day > LAST_SUMMARY_DAY or lagos_now().hour < SEND_FROM_HOUR:
        return

    last = today.replace(day=1) - timedelta(days=1)
    first = last.replace(day=1)

    def tell(db: Session, user: User) -> EmailMessage | None:
        # The same numbers as on the dashboard.
        month = get_dashboard(db, user, first, last)
        return notify(
            db,
            user,
            "monthly_summary",
            f"{user.id}:{first:%Y-%m}",
            title=f"Your {first:%B %Y} summary",
            body=f"Salary received: {format_naira(month.salary_received)}",
            details=[
                f"To wallets: {format_naira(month.allocated.to_wallets)}",
                "To beneficiaries: "
                + format_naira(month.allocated.to_beneficiaries),
                f"Left over: {format_naira(month.remaining.amount)}",
                *failed_line(db, user, first, last),
            ],
        )

    tell_everyone(
        new_session, "monthly_summary", users_with_money_in(first, last), tell
    )
