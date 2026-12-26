"""Tell users what happened: in the app, and by email.

notify() saves the message and queues the email together with the event
itself, so nobody hears about money that didn't move.
"""

import html
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal, get_args
from uuid import UUID

from sqlalchemy import Select, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.core.errors import AppError
from app.db.pagination import PAGE_SIZE, fetch_page
from app.integrations.email.base import EmailMessage
from app.models.notification import (
    BODY_LENGTH,
    TITLE_LENGTH,
    Notification,
    NotificationPreference,
)
from app.models.user import User
from app.schemas.notification import (
    MessageType,
    NotificationOut,
    NotificationPage,
)
from app.services.email_queue import queue_email

Channel = Literal["in_app", "email"]
CHANNELS: tuple[Channel, ...] = get_args(Channel)

# transaction or split, and its id
Link = tuple[str, UUID]


@dataclass(frozen=True)
class Rules:
    """Where a type of message can go, and if it can be turned off."""

    channels: frozenset[Channel]
    required: bool = False


IN_APP: frozenset[Channel] = frozenset({"in_app"})
EMAIL: frozenset[Channel] = frozenset({"email"})

# In the order the settings page shows them.
MESSAGE_TYPES: dict[MessageType, Rules] = {
    "salary_received": Rules(IN_APP | EMAIL),
    "split_completed": Rules(IN_APP),
    "transfer_receipt": Rules(EMAIL),
    "transfer_delayed": Rules(IN_APP),
    "transfer_failed": Rules(IN_APP | EMAIL, required=True),
    "upcoming_split": Rules(IN_APP),
    "monthly_summary": Rules(EMAIL),
    "security_alert": Rules(IN_APP | EMAIL, required=True),
    "verification_result": Rules(IN_APP | EMAIL, required=True),
}


# ---------------------------------------------------------
# CREATE
# ---------------------------------------------------------

def channels_in_use(
    db: Session,
    user_id: UUID,
    type_: MessageType,
) -> frozenset[Channel]:
    """Where this user wants this type of message."""
    rules = MESSAGE_TYPES[type_]
    if rules.required:
        return rules.channels

    turned_off = db.scalars(
        select(NotificationPreference.channel).where(
            NotificationPreference.user_id == user_id,
            NotificationPreference.type == type_,
            NotificationPreference.enabled.is_(False),
        )
    )
    return rules.channels - set(turned_off)


def shorten(text: str, length: int) -> str:
    return text if len(text) <= length else text[: length - 1] + "…"


def build_email(to: str, subject: str, lines: list[str]) -> EmailMessage:
    """Plain text in. Names come from users, so they're escaped here."""
    return EmailMessage(
        to=to,
        subject=subject,
        html="".join(f"<p>{html.escape(line)}</p>" for line in lines),
        text="\n\n".join(lines),
    )


def event_key(type_: MessageType, event: object) -> str:
    return f"{type_}:{event}"


def notify(
    db: Session,
    user: User,
    type_: MessageType,
    event: object,
    title: str,
    body: str,
    link: Link | None = None,
    details: list[str] | None = None,
    own_email: bool = False,
) -> None:
    """Save one message, and queue its email if there is one.

    The caller commits.

    event says what happened, for example a transaction id. The same
    event is never announced twice. details are extra lines, only for
    the email. The title is also the subject, so no names in it.
    own_email means the caller sends a better one, so don't send ours.

    This runs together with moving money, so it must never fail:
    - Text is cut to fit. Too long would be a database error.
    - A repeated event is skipped by the database, without an error.
    """
    channels = channels_in_use(db, user.id, type_)
    link_type, link_id = link or (None, None)

    saved = db.scalar(
        insert(Notification)
        .values(
            user_id=user.id,
            type=type_,
            title=shorten(title, TITLE_LENGTH),
            body=shorten(body, BODY_LENGTH),
            link_type=link_type,
            link_id=link_id,
            in_app="in_app" in channels,
            event_key=event_key(type_, event),
        )
        .on_conflict_do_nothing(index_elements=[Notification.event_key])
        .returning(Notification.id)
    )

    if saved is not None and "email" in channels and not own_email:
        lines = [body, *(details or [])]
        queue_email(db, build_email(user.email, title, lines))


# ---------------------------------------------------------
# READ
# ---------------------------------------------------------

def shown_to(user: User) -> Select:
    return select(Notification).where(
        Notification.user_id == user.id,
        Notification.in_app,
    )


def count_unread(db: Session, user: User) -> int:
    return db.scalar(
        shown_to(user)
        .where(Notification.read_at.is_(None))
        .with_only_columns(func.count())
    )


def list_notifications(
    db: Session,
    user: User,
    unread: bool,
    page: int,
) -> NotificationPage:
    query = shown_to(user).order_by(
        Notification.created_at.desc(), Notification.id.desc()
    )
    if unread:
        query = query.where(Notification.read_at.is_(None))

    rows, total = fetch_page(db, query, page)

    return NotificationPage(
        items=[NotificationOut.model_validate(row) for (row,) in rows],
        page=page,
        page_size=PAGE_SIZE,
        total=total,
        unread_count=count_unread(db, user),
    )


def mark_read(db: Session, user: User, notification_id: UUID) -> None:
    notification = db.scalar(
        shown_to(user).where(Notification.id == notification_id)
    )
    if notification is None:
        raise AppError(
            404, "notification_not_found", "Notification not found."
        )

    if notification.read_at is None:
        notification.read_at = datetime.now(UTC)
        db.commit()


def mark_all_read(db: Session, user: User) -> None:
    db.execute(
        update(Notification)
        .where(
            Notification.user_id == user.id,
            Notification.in_app,
            Notification.read_at.is_(None),
        )
        .values(read_at=datetime.now(UTC))
    )
    db.commit()
