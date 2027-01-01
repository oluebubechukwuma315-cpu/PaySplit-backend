from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.schemas.common import Page

MessageType = Literal[
    "salary_received",
    "split_completed",
    "transfer_receipt",
    "transfer_delayed",
    "transfer_failed",
    "upcoming_split",
    "monthly_summary",
    "security_alert",
    "verification_result",
]


class NotificationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    type: str
    title: str
    body: str
    # transaction, split, or null
    link_type: str | None
    link_id: UUID | None
    read_at: datetime | None
    created_at: datetime


class NotificationPage(Page[NotificationOut]):
    # All of them, not only the ones on this page.
    unread_count: int


class ChannelsOut(BaseModel):
    """Which channels PaySplit has."""

    in_app: bool = True
    email: bool = True
    push: bool = False
    sms: bool = False


class PreferenceOut(BaseModel):
    type: str
    # Null: this type is never sent there.
    in_app: bool | None
    email: bool | None
    # Can't be turned off.
    required: bool


class PreferencesOut(BaseModel):
    channels: ChannelsOut = ChannelsOut()
    items: list[PreferenceOut]


class PreferenceChange(BaseModel):
    # So asking for push gives an error, not a silent "OK".
    model_config = ConfigDict(extra="forbid")

    type: MessageType
    # Left out means no change.
    in_app: bool | None = None
    email: bool | None = None


class PreferencesRequest(BaseModel):
    """Types that aren't in the list don't change."""

    items: list[PreferenceChange] = Field(min_length=1, max_length=20)

    @field_validator("items")
    @classmethod
    def refuse_repeats(
        cls, value: list[PreferenceChange]
    ) -> list[PreferenceChange]:
        if len({item.type for item in value}) != len(value):
            raise ValueError("Send each type once.")
        return value
