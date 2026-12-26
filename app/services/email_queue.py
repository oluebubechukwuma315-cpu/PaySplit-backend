"""Send every email once, without making anyone wait for it.

queue_email() saves the email together with whatever caused it. If that
is undone, so is the email. The mailer sends it a moment later, and
tries again if that fails.

It can still go out twice, if we stop between sending it and deleting
the row. Twice is better than never. Resend also recognises the id.
"""

import logging
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import settings
from app.integrations.email import send_email
from app.integrations.email.base import EmailMessage
from app.models.queued_email import QueuedEmail

logger = logging.getLogger(__name__)

# After each failure. Together less than the 24 hours that Resend
# remembers an id.
RETRY_AFTER = [
    timedelta(seconds=10),
    timedelta(minutes=1),
    timedelta(minutes=5),
    timedelta(minutes=15),
    timedelta(hours=1),
    timedelta(hours=3),
    timedelta(hours=6),
    timedelta(hours=12),
]

# Nobody else takes an email for this long after a mailer picks it.
RESERVED_FOR = timedelta(minutes=2)

MAX_PER_RUN = 100

# The email server is probably down. Don't wait for a timeout for each.
MAX_FAILURES_PER_RUN = 3


# ---------------------------------------------------------
# QUEUE. The caller commits.
# ---------------------------------------------------------

def queue_email(
    db: Session,
    message: EmailMessage,
    expires_at: datetime | None = None,
) -> None:
    db.add(
        QueuedEmail(
            to_address=message.to,
            subject=message.subject,
            html=message.html,
            text=message.text,
            expires_at=expires_at,
            next_attempt_at=datetime.now(UTC),
        )
    )


def queue_code(db: Session, message: EmailMessage) -> None:
    """An email with a code in it.

    A new code cancels the old one, so the old email mustn't arrive any
    more. After a code expires there's no point in sending it either.
    """
    db.execute(
        delete(QueuedEmail).where(
            QueuedEmail.to_address == message.to,
            QueuedEmail.subject == message.subject,
            QueuedEmail.expires_at.is_not(None),
        )
    )
    queue_email(
        db,
        message,
        datetime.now(UTC) + timedelta(minutes=settings.otp_ttl_minutes),
    )


# ---------------------------------------------------------
# SEND
# ---------------------------------------------------------

def drop_expired(db: Session) -> None:
    dropped = db.execute(
        delete(QueuedEmail)
        .where(QueuedEmail.expires_at <= datetime.now(UTC))
        .returning(QueuedEmail.id)
    ).all()
    db.commit()

    if dropped:
        logger.error("Codes not sent in time: %s", len(dropped))


def reserve_next(db: Session) -> QueuedEmail | None:
    """Take the next email that's due. Codes first: someone is waiting.

    No lock is held afterwards, because sending can be slow. The new
    next_attempt_at keeps other mailers away instead.
    """
    now = datetime.now(UTC)
    email = db.scalar(
        select(QueuedEmail)
        .where(QueuedEmail.next_attempt_at <= now)
        .order_by(
            QueuedEmail.expires_at.asc().nulls_last(),
            QueuedEmail.next_attempt_at,
        )
        .limit(1)
        .with_for_update(skip_locked=True)
    )
    if email is not None:
        email.attempts += 1
        email.next_attempt_at = now + RESERVED_FOR

    db.commit()
    return email


def change(db: Session, email_id: UUID, **values) -> None:
    """The row may be gone: a newer code replaces an older one."""
    db.execute(
        update(QueuedEmail).where(QueuedEmail.id == email_id).values(**values)
    )
    db.commit()


def try_later(db: Session, email: QueuedEmail, error: Exception) -> None:
    # Our log never has the address or the text, only the id.
    problem = type(error).__name__
    last_error = f"{problem}: {error}"[:200]

    if email.attempts > len(RETRY_AFTER):
        logger.error("Email given up: id=%s error=%s", email.id, problem)
        # Keep the row, so someone can look. Nobody needs the text.
        change(
            db,
            email.id,
            next_attempt_at=None,
            html="",
            text="",
            last_error=last_error,
        )
        return

    logger.warning(
        "Email not sent: id=%s attempts=%s error=%s",
        email.id,
        email.attempts,
        problem,
    )
    change(
        db,
        email.id,
        next_attempt_at=(
            datetime.now(UTC) + RETRY_AFTER[email.attempts - 1]
        ),
        last_error=last_error,
    )


def send(db: Session, email: QueuedEmail) -> bool:
    try:
        send_email(
            to=email.to_address,
            subject=email.subject,
            html=email.html,
            text=email.text,
            key=str(email.id),
        )
    except Exception as exc:  # noqa: BLE001  (every sender fails its own way)
        try_later(db, email, exc)
        return False

    db.execute(delete(QueuedEmail).where(QueuedEmail.id == email.id))
    db.commit()
    return True


def send_waiting_emails(new_session: sessionmaker) -> None:
    """The mailer's job. The only place emails go out from."""
    failures = 0

    with new_session() as db:
        drop_expired(db)

    for _ in range(MAX_PER_RUN):
        with new_session() as db:
            email = reserve_next(db)
            if email is None:
                return

            if not send(db, email):
                failures += 1

        if failures == MAX_FAILURES_PER_RUN:
            return
