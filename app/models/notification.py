import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    String,
)
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql import func

from app.db.session import Base

TITLE_LENGTH = 100
BODY_LENGTH = 300


class Notification(Base):
    """Something we told the user, once."""

    __tablename__ = "notifications"

    __table_args__ = (
        Index("ix_notifications_user_created", "user_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True,
        default=uuid.uuid4,
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id"),
        nullable=False,
    )

    # See MESSAGE_TYPES in services/notifications.py.
    type: Mapped[str] = mapped_column(
        String(30),
        nullable=False,
    )

    title: Mapped[str] = mapped_column(
        String(TITLE_LENGTH),
        nullable=False,
    )

    body: Mapped[str] = mapped_column(
        String(BODY_LENGTH),
        nullable=False,
    )

    # What the app opens when it's tapped: transaction, split or nothing.
    link_type: Mapped[str | None] = mapped_column(
        String(20),
        nullable=True,
    )

    link_id: Mapped[uuid.UUID | None] = mapped_column(
        nullable=True,
    )

    # False: never shown. The row is only here to remember the event.
    in_app: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
    )

    # Names the event, such as salary_received:<transaction id>.
    # Unique, so nobody hears about the same thing twice.
    event_key: Mapped[str] = mapped_column(
        String(100),
        unique=True,
        nullable=False,
    )

    read_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )


class NotificationPreference(Base):
    """What a user changed. No row means it's on."""

    __tablename__ = "notification_preferences"

    __table_args__ = (
        CheckConstraint(
            "channel IN ('in_app', 'email')",
            name="ck_notification_preferences_channel",
        ),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id"),
        primary_key=True,
    )

    type: Mapped[str] = mapped_column(
        String(30),
        primary_key=True,
    )

    channel: Mapped[str] = mapped_column(
        String(10),
        primary_key=True,
    )

    enabled: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
    )
