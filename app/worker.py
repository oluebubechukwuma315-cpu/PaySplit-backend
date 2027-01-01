"""Background jobs. Run with: python -m app.worker

With --once, every job runs once and the program stops. Use that where
the host offers scheduled jobs instead of workers. Codes would then wait
for the next run, so also set SEND_EMAILS_IN_API=true.
"""

import logging
import signal
import sys
import threading
from collections.abc import Callable

from sqlalchemy.orm import sessionmaker

import app.models  # noqa: F401  (every table must be known)
from app.db.session import SessionLocal
from app.mailer import mailer
from app.services.email_queue import send_waiting_emails
from app.services.pay_in_matching import expire_old_pay_ins
from app.services.payouts import send_due_transfers
from app.services.reconciliation import run_daily_check
from app.services.scheduled_messages import (
    remind_before_payday,
    send_monthly_summaries,
)
from app.services.splits import split_due_payins

logger = logging.getLogger(__name__)

SECONDS_BETWEEN_RUNS = 10

JOBS = [
    split_due_payins,
    send_due_transfers,
    run_daily_check,
    remind_before_payday,
    send_monthly_summaries,
    expire_old_pay_ins,
]


def run_jobs(jobs: list[Callable[[sessionmaker], None]]) -> None:
    for job in jobs:
        try:
            job(SessionLocal)
        except Exception:
            # The next run tries again. The other jobs still run.
            logger.exception("Job failed: %s", job.__name__)


def main() -> None:
    logging.basicConfig(level=logging.INFO)

    if "--once" in sys.argv:
        # Emails last, so those from the other jobs go out as well.
        run_jobs([*JOBS, send_waiting_emails])
        return

    # When Docker stops us, finish the current job first.
    stop = threading.Event()
    for name in (signal.SIGTERM, signal.SIGINT):
        signal.signal(name, lambda *_: stop.set())

    logger.info("Worker started.")
    with mailer(SessionLocal):
        while not stop.is_set():
            run_jobs(JOBS)
            stop.wait(SECONDS_BETWEEN_RUNS)
    logger.info("Worker stopped.")


if __name__ == "__main__":
    main()
