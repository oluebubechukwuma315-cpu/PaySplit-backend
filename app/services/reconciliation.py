"""Once a day, compare what we wrote down with what Paystack says."""

import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy.orm import Session, sessionmaker

from app.core.config import settings
from app.integrations.payments import get_payment_provider
from app.integrations.payments.base import PaymentRejected
from app.services.auth import record_audit
from app.services.job_runs import finish_run, start_run, tomorrow_at
from app.services.ledger import get_balance, get_or_create_account
from app.services.salary import find_salary, record_salary
from app.services.splits import split_if_due

logger = logging.getLogger(__name__)

JOB_NAME = "daily_check"

# One in the morning in Lagos, when little money is moving.
RUN_AT_HOUR = 1

# Look back a bit further than the last run, so nothing falls between.
OVERLAP = timedelta(days=1)


def find_missing_salaries(new_session: sessionmaker, since: datetime) -> None:
    """Record salaries whose webhook never reached us."""
    for reference in get_payment_provider().list_salary_payments(since):
        with new_session() as db:
            if find_salary(db, reference) is not None:
                continue

            try:
                payin = record_salary(db, reference)
            except PaymentRejected:
                logger.error("Can't look up salary: reference=%s", reference)
                continue

            if payin is not None:
                logger.warning("Found a missed salary: %s", payin.reference)
                split_if_due(db, payin)


def compare_balance(db: Session) -> bool:
    """Does Paystack hold what the ledger says? Never fixes anything."""
    theirs = get_payment_provider().get_balance()
    ours = get_balance(db, get_or_create_account(db, "provider_balance"))
    on_its_way = get_balance(
        db, get_or_create_account(db, "payouts_in_transit")
    )

    # We don't know yet if Paystack takes the money when we send or when
    # the bank confirms. Until we do, both are fine.
    matches = ours - on_its_way <= theirs <= ours

    if not matches:
        logger.error(
            "Paystack's balance is wrong: theirs=%s ours=%s on_its_way=%s",
            theirs,
            ours,
            on_its_way,
        )
        record_audit(db, action="reconciliation_mismatch")

    db.commit()
    return matches


def run_daily_check(new_session: sessionmaker) -> None:
    # The fake keeps its money in memory, separately in the API and in
    # the worker. There's nothing to compare.
    if settings.payment_provider == "fake":
        return

    started_at = datetime.now(UTC)
    with new_session() as db:
        run = start_run(db, JOB_NAME)

    if run is None:
        return

    since = (run.last_success_at or started_at) - OVERLAP
    find_missing_salaries(new_session, since)

    with new_session() as db:
        compare_balance(db)
        finish_run(db, JOB_NAME, started_at, tomorrow_at(RUN_AT_HOUR))
