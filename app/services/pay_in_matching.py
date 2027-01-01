"""Connect a salary that arrived to the test pay-in that expected it."""

import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.models.admin_pay_in import AdminPayIn
from app.models.transaction import Transaction

logger = logging.getLogger(__name__)

WAIT_FOR = timedelta(hours=24)


def confirm_pay_in(db: Session, salary: Transaction) -> None:
    """Did an admin expect this salary? The caller commits. Never raises.

    The oldest one with the same user and amount gets it. This runs
    while a salary is being saved, and a label isn't worth losing a
    salary for, so any problem here is only logged.
    """
    now = datetime.now(UTC)
    expected = (
        select(AdminPayIn.id)
        .where(
            AdminPayIn.status == "submitted",
            AdminPayIn.user_id == salary.user_id,
            AdminPayIn.amount == salary.amount,
            AdminPayIn.created_at >= now - WAIT_FOR,
        )
        .order_by(AdminPayIn.created_at, AdminPayIn.id)
        .limit(1)
        .with_for_update(skip_locked=True)
        .scalar_subquery()
    )

    try:
        with db.begin_nested():
            db.execute(
                update(AdminPayIn)
                .where(AdminPayIn.id == expected)
                .values(
                    status="confirmed",
                    transaction_id=salary.id,
                    confirmed_at=now,
                )
                .execution_options(synchronize_session=False)
            )
    except SQLAlchemyError:
        logger.exception("Pay-in not matched: salary=%s", salary.reference)


def expire_old_pay_ins(new_session: sessionmaker) -> None:
    """The worker's job. Nobody paid these."""
    with new_session() as db:
        db.execute(
            update(AdminPayIn)
            .where(
                AdminPayIn.status == "submitted",
                AdminPayIn.created_at < datetime.now(UTC) - WAIT_FOR,
            )
            .values(status="expired")
        )
        db.commit()
