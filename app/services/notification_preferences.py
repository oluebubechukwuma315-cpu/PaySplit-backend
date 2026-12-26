from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.core.client import ClientInfo
from app.core.errors import AppError
from app.models.notification import NotificationPreference
from app.models.user import User
from app.schemas.notification import (
    MessageType,
    PreferenceOut,
    PreferencesOut,
    PreferencesRequest,
)
from app.services.audit import audit
from app.services.notifications import CHANNELS, MESSAGE_TYPES, Channel


def get_preferences(db: Session, user: User) -> PreferencesOut:
    saved = {
        (row.type, row.channel): row.enabled
        for row in db.scalars(
            select(NotificationPreference)
            .where(NotificationPreference.user_id == user.id)
            .execution_options(populate_existing=True)
        )
    }

    def is_on(type_: MessageType, channel: Channel) -> bool | None:
        rules = MESSAGE_TYPES[type_]
        if channel not in rules.channels:
            return None
        return rules.required or saved.get((type_, channel), True)

    return PreferencesOut(
        items=[
            PreferenceOut(
                type=type_,
                in_app=is_on(type_, "in_app"),
                email=is_on(type_, "email"),
                required=rules.required,
            )
            for type_, rules in MESSAGE_TYPES.items()
        ]
    )


def check_change(type_: MessageType, channel: Channel, enabled: bool) -> None:
    rules = MESSAGE_TYPES[type_]

    if channel not in rules.channels:
        raise AppError(
            422,
            "channel_unavailable",
            f"{type_} is never sent by {channel}.",
        )

    if rules.required and not enabled:
        raise AppError(
            422, "preference_required", f"{type_} can't be turned off."
        )


def save_preferences(
    db: Session,
    user: User,
    data: PreferencesRequest,
    client: ClientInfo,
) -> PreferencesOut:
    """All of the changes, or none of them."""
    changes = [
        (item.type, channel, getattr(item, channel))
        # Always in the same order, so two requests can't deadlock.
        for item in sorted(data.items, key=lambda item: item.type)
        for channel in CHANNELS
        if getattr(item, channel) is not None
    ]
    for change in changes:
        check_change(*change)

    for type_, channel, enabled in changes:
        db.execute(
            insert(NotificationPreference)
            .values(
                user_id=user.id,
                type=type_,
                channel=channel,
                enabled=enabled,
            )
            .on_conflict_do_update(
                index_elements=["user_id", "type", "channel"],
                set_={"enabled": enabled},
            )
        )

    audit(db, "notification_preferences_updated", user, client)
    db.commit()

    return get_preferences(db, user)
