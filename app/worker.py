"""Background jobs. Run with: python -m app.worker

With --once, every job runs once and the program stops. Use that where
the host offers scheduled jobs instead of workers.
"""

import logging
import signal
import sys
import threading

import app.models  # noqa: F401  (every table must be known)
from app.db.session import SessionLocal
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


def run_jobs() -> None:
    for job in JOBS:
        try:
            job(SessionLocal)
        except Exception:
            # The next run tries again. The other jobs still run.
            logger.exception("Job failed: %s", job.__name__)


def main() -> None:
    logging.basicConfig(level=logging.INFO)

    if "--once" in sys.argv:
        run_jobs()
        return

    # When Docker stops us, finish the current job first.
    stop = threading.Event()
    for name in (signal.SIGTERM, signal.SIGINT):
        signal.signal(name, lambda *_: stop.set())

    logger.info("Worker started.")
    while not stop.is_set():
        run_jobs()
        stop.wait(SECONDS_BETWEEN_RUNS)
    logger.info("Worker stopped.")


if __name__ == "__main__":
    main()
