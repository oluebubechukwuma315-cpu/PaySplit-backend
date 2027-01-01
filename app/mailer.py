"""Send waiting emails, next to whatever else this program does.

It has its own thread. Codes must arrive quickly, so they can't wait for
transfers, and a slow email server must not hold up transfers.
"""

import logging
import threading
from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy.orm import sessionmaker

from app.services.email_queue import send_waiting_emails

logger = logging.getLogger(__name__)

SECONDS_BETWEEN_RUNS = 1

# If something is really broken, don't write an error every second.
SECONDS_AFTER_ERROR = 10


def keep_sending(new_session: sessionmaker, stop: threading.Event) -> None:
    while not stop.is_set():
        pause = SECONDS_BETWEEN_RUNS
        try:
            send_waiting_emails(new_session)
        except Exception:
            logger.exception("Mailer failed.")
            pause = SECONDS_AFTER_ERROR
        stop.wait(pause)


@contextmanager
def mailer(new_session: sessionmaker) -> Iterator[None]:
    """Emails go out until this block ends."""
    stop = threading.Event()
    thread = threading.Thread(
        target=keep_sending, args=(new_session, stop), daemon=True
    )
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join(timeout=15)
